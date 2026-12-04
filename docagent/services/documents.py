"""Originals and immutable revisions with Unicode code point block offsets."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import multiprocessing
from pathlib import Path
import re
import unicodedata
import zlib
from uuid import NAMESPACE_URL, uuid4, uuid5
from zipfile import BadZipFile, ZipFile

from sqlalchemy import delete, or_, select, update

from docagent.core.config import settings
from docagent.core.errors import AppError, inaccessible
from docagent.integrations.storage import remove_file, save_file
from docagent.models.tables import Claim, Chunk, Document, Export, Finding, Output, Revision, Source
from docagent.integrations.vector_store import vector_store


def digest(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def _clean(text: str) -> str:
    return unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n")).strip()


def _check_text(text: str, limit: int | None = None) -> None:
    if not isinstance(text, str) or not text.strip():
        raise AppError("EMPTY_DOCUMENT", "The document has no usable text")
    if any((ord(char) < 32 and char not in "\t\n\r") or 0xD800 <= ord(char) <= 0xDFFF or ord(char) in {0xFFFE, 0xFFFF} for char in text):
        raise AppError("UNREADABLE_DOCUMENT", "The document contains unsupported binary content")
    # UTF-8 bytes conservatively bound tokenizer output, including dense CJK text.
    if len(text.encode("utf-8")) > (limit or settings().max_extracted_tokens):
        raise AppError("EXTRACTED_CONTENT_TOO_LARGE", "Extracted text exceeds the configured conservative token budget", 413)


def _offsets(blocks: list[dict]) -> list[dict]:
    position = 0
    section = []
    for block in blocks:
        if block["kind"] == "heading":
            section = section[:block.get("level", 1) - 1] + [block["text"]]
        block["section"] = list(section)
        block["start"] = position
        block["end"] = position + len(block["text"])
        block["hash"] = digest(block["text"])
        position = block["end"] + 2
    return blocks


def normalize_text(text: str, source: str) -> list[dict]:
    """NFC text, LF newlines, stripped blocks; offsets index joined block text.

    Extraction coordinates refer to the original and never move after edits.
    """
    _check_text(text)
    text = _clean(text)
    blocks, section = [], []
    parts = re.split(r"\n\s*\n", text)
    for paragraph, part in enumerate(parts, 1):
        # Keep wrapped prose together while exposing Markdown structural lines.
        lines = part.strip().splitlines()
        groups, prose = [], []
        for line in lines:
            line = line.strip()
            structural = bool(re.match(r"^(#{1,6}\s|[-*+]\s|\d+[.)]\s|\|)", line))
            if structural:
                if prose:
                    groups.append("\n".join(prose))
                    prose = []
                groups.append(line)
            else:
                prose.append(line)
        if prose:
            groups.append("\n".join(prose))
        for group in groups:
            heading = re.match(r"^(#{1,6})\s+(.*)", group)
            item = re.match(r"^(?:[-*+]|\d+[.)])\s+(.*)", group)
            kind, value = "paragraph", group
            if heading:
                kind, value = "heading", heading[2]
                level = len(heading[1])
                section = section[:level - 1] + [value]
            elif item:
                kind, value = "list_item", item[1]
            elif group.startswith("|"):
                kind, value = "table", group.strip("|").strip()
            if value.strip():
                block = {"id": str(uuid5(NAMESPACE_URL, f"{source}:{len(blocks)}")), "kind": kind, "text": value.strip(), "section": list(section), "source_location": {"paragraph": paragraph}}
                if heading:
                    block["level"] = len(heading[1])
                blocks.append(block)
    if not blocks:
        raise AppError("EMPTY_DOCUMENT", "The document has no usable text")
    return _offsets(blocks)


def replace_block(blocks: list[dict], block_id: str, text: str) -> list[dict]:
    _check_text(text)
    result = deepcopy(blocks)
    target = next((block for block in result if block["id"] == block_id), None)
    if target is None:
        raise AppError("INVALID_BLOCK", "The target block is unavailable", 400)
    target["text"] = _clean(text)
    _offsets(result)
    _check_text("\n\n".join(block["text"] for block in result))
    return result


def _extract_worker(connection, kind: str, data: bytes, limits: dict) -> None:
    """A killable process bounds parser CPU time on both Windows and Linux."""
    try:
        blocks = []
        if kind == "pdf":
            from pypdf import PdfReader
            from pypdf import filters
            expanded = 0

            def bounded_decompress(data):
                nonlocal expanded
                remaining = limits["decompressed"] - expanded
                decoder = zlib.decompressobj()
                result = decoder.decompress(data, max(1, remaining + 1))
                if len(result) > remaining or decoder.unconsumed_tail:
                    raise AppError("DECOMPRESSION_LIMIT", "Expanded PDF content exceeds the configured limit", 413)
                expanded += len(result)
                return result

            # Child-local override bounds Flate/xref expansion before allocation.
            filters.decompress = bounded_decompress
            reader = PdfReader(BytesIO(data))
            if reader.is_encrypted:
                raise AppError("ENCRYPTED_DOCUMENT", "Encrypted PDFs are unsupported")
            if len(reader.pages) > limits["pages"]:
                raise AppError("PDF_PAGE_LIMIT", "PDF exceeds the configured page limit", 413)
            page_bytes = 0
            for page_number, page in enumerate(reader.pages, 1):
                # Compressed PDF streams are another decompression boundary.
                contents = page.get_contents()
                page_bytes += len(contents.get_data()) if contents is not None else 0
                if page_bytes > limits["decompressed"]:
                    raise AppError("DECOMPRESSION_LIMIT", "Expanded PDF content exceeds the configured limit", 413)
                value = page.extract_text() or ""
                if not value.strip():
                    continue
                _check_text(value, limits["tokens"])
                page_blocks = normalize_text(value, f"pdf:{page_number}")
                for block in page_blocks:
                    block["source_location"]["page"] = page_number
                blocks.extend(page_blocks)
            if not blocks:
                raise AppError("SCANNED_PDF", "No extractable PDF text; scanned PDFs require OCR, which is unsupported")
        else:
            from docx import Document as DocxDocument
            from docx.oxml.ns import qn
            from docx.table import Table
            from docx.text.paragraph import Paragraph
            document = DocxDocument(BytesIO(data))
            paragraph_number, table_number = 0, 0
            section = []
            for element in document.element.body:
                if element.tag == qn("w:p"):
                    paragraph_number += 1
                    paragraph = Paragraph(element, document)
                    value = _clean(paragraph.text)
                    if not value:
                        continue
                    kind = "paragraph"
                    level = 1
                    if paragraph.style and paragraph.style.name.startswith("Heading"):
                        kind = "heading"
                        match = re.search(r"\d+$", paragraph.style.name)
                        level = min(int(match[0]), 6) if match else 1
                        section = section[:level - 1] + [value]
                    elif (paragraph.style and "List" in paragraph.style.name) or element.xpath("./w:pPr/w:numPr"):
                        kind = "list_item"
                    block = {"id": str(uuid5(NAMESPACE_URL, f"docx:p:{paragraph_number}")), "kind": kind, "text": value, "section": list(section), "source_location": {"paragraph": paragraph_number}}
                    if kind == "heading":
                        block["level"] = level
                    blocks.append(block)
                elif element.tag == qn("w:tbl"):
                    table_number += 1
                    for row_number, row in enumerate(Table(element, document).rows, 1):
                        value = " | ".join(_clean(cell.text) for cell in row.cells)
                        if value.strip(" |"):
                            blocks.append({"id": str(uuid5(NAMESPACE_URL, f"docx:t:{table_number}:{row_number}")), "kind": "table", "text": value, "section": list(section), "source_location": {"table": table_number, "row": row_number}})
                if sum(len(b["text"].encode("utf-8")) for b in blocks) > limits["tokens"]:
                    raise AppError("EXTRACTED_CONTENT_TOO_LARGE", "Extracted text exceeds the configured token budget", 413)
            if not blocks:
                raise AppError("EMPTY_DOCUMENT", "The DOCX document has no usable text")
        result = "\n\n".join(block["text"] for block in blocks)
        _check_text(result, limits["tokens"])
        connection.send(("ok", result, _offsets(blocks)))
    except AppError as exc:
        connection.send(("error", exc.code, exc.message, exc.status))
    except Exception:
        connection.send(("error", "UNREADABLE_DOCUMENT", "The document could not be parsed", 400))
    finally:
        connection.close()


def extract_upload(filename: str, data: bytes) -> tuple[str, list[dict]]:
    config = settings()
    kind = Path(filename).suffix.lower().lstrip(".")
    if kind not in {"txt", "docx", "pdf"}:
        raise AppError("UNSUPPORTED_CONTENT", "Supported uploads are TXT, DOCX, and text-based PDF", 415)
    if len(data) > config.max_upload_mb * 1024 * 1024:
        raise AppError("UPLOAD_TOO_LARGE", "Upload exceeds the configured size limit", 413)
    if not data:
        raise AppError("EMPTY_DOCUMENT", "The uploaded file is empty")
    if kind == "txt":
        try:
            value = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise AppError("UNREADABLE_DOCUMENT", "TXT files must use UTF-8 encoding") from None
        blocks = normalize_text(value, "txt")
        return "\n\n".join(block["text"] for block in blocks), blocks
    expanded_limit = config.max_decompressed_mb * 1024 * 1024
    if kind == "docx":
        try:
            with ZipFile(BytesIO(data)) as archive:
                entries = archive.infolist()
                if any(entry.flag_bits & 1 for entry in entries):
                    raise AppError("ENCRYPTED_DOCUMENT", "Encrypted DOCX archives are unsupported")
                if len(entries) > 4096 or sum(entry.file_size for entry in entries) > expanded_limit:
                    raise AppError("DECOMPRESSION_LIMIT", "Expanded DOCX content exceeds the configured limit", 413)
        except BadZipFile:
            raise AppError("UNREADABLE_DOCUMENT", "The DOCX archive is invalid") from None
    context = multiprocessing.get_context("spawn")
    receive, send = context.Pipe(duplex=False)
    process = context.Process(target=_extract_worker, args=(send, kind, data, {"pages": config.max_pdf_pages, "tokens": config.max_extracted_tokens, "decompressed": expanded_limit}), daemon=True)
    process.start()
    send.close()
    try:
        if not receive.poll(config.extraction_timeout_seconds):
            raise AppError("EXTRACTION_TIMEOUT", "Document extraction exceeded its processing deadline", 408)
        try:
            result = receive.recv()
        except EOFError:
            raise AppError("UNREADABLE_DOCUMENT", "The document parser stopped unexpectedly") from None
        if result[0] == "error":
            raise AppError(result[1], result[2], result[3])
        return result[1], result[2]
    finally:
        receive.close()
        if process.is_alive():
            process.terminate()
        process.join(timeout=2)


class DocumentService:
    def __init__(self, db, workspace_id: str):
        self.db, self.workspace_id = db, workspace_id

    def get(self, document_id: str, lock: bool = False) -> Document:
        query = select(Document).where(Document.id == document_id, Document.workspace_id == self.workspace_id)
        if lock:
            self.db.execute(update(Document).where(Document.id == document_id,
                Document.workspace_id == self.workspace_id).values(title=Document.title))
            query = query.execution_options(populate_existing=True)
        document = self.db.scalar(query)
        if document is None:
            raise inaccessible()
        return document

    def revision(self, doc: Document, revision_id: str | None = None) -> Revision:
        if doc.workspace_id != self.workspace_id:
            raise inaccessible()
        revision = self.db.scalar(select(Revision).where(Revision.id == (revision_id or doc.current_revision_id), Revision.document_id == doc.id))
        if revision is None:
            raise inaccessible()
        return revision

    def create(self, title: str, text: str, source_kind: str = "text", metadata: dict | None = None, original: bytes | str | None = None, blocks: list[dict] | None = None) -> tuple[Document, Revision]:
        if not title.strip() or len(title) > 300:
            raise AppError("INVALID_DOCUMENT", "Document title must contain 1 to 300 characters")
        normalized = deepcopy(blocks) if blocks is not None else normalize_text(text, source_kind)
        value = "\n\n".join(block["text"] for block in normalized)
        _check_text(value)
        original = text if original is None else original
        data = original.encode("utf-8") if isinstance(original, str) else original
        if len(data) > settings().max_upload_mb * 1024 * 1024:
            raise AppError("UPLOAD_TOO_LARGE", "Original input exceeds the configured size limit", 413)
        path = save_file(data, source_kind if source_kind in {"txt", "docx", "pdf"} else "json" if source_kind == "exhibit" else "txt")
        try:
            document = Document(workspace_id=self.workspace_id, title=title.strip(), purpose="museum_exhibit" if source_kind == "exhibit" else "general", source_kind=source_kind, source_metadata=metadata or {}, original_path=path, indexing_state="pending")
            self.db.add(document)
            self.db.flush()
            revision = Revision(document_id=document.id, number=1, text=value, blocks=_offsets(normalized))
            self.db.add(revision)
            self.db.flush()
            document.current_revision_id = revision.id
            self._schedule_index(document, revision)
            self.db.commit()
            return document, revision
        except Exception:
            self.db.rollback()
            remove_file(path)
            raise

    def _schedule_index(self, document: Document, revision: Revision) -> None:
        from docagent.services.runs import RunService
        RunService.enqueue(self.db, self.workspace_id, document.id, revision.id, "index", {}, commit=False)

    def _save_revision(self, document: Document, blocks: list[dict]) -> Revision:
        current = self.revision(document)
        value = "\n\n".join(block["text"] for block in blocks)
        _check_text(value)
        revision = Revision(document_id=document.id, number=current.number + 1, text=value, blocks=_offsets(deepcopy(blocks)))
        self.db.add(revision)
        self.db.flush()
        document.current_revision_id, document.indexing_state = revision.id, "pending"
        old = {block["id"]: (block["text"], block["kind"], block.get("section")) for block in current.blocks}
        new = {block["id"]: (block["text"], block["kind"], block.get("section")) for block in revision.blocks}
        changed = {key for key in old.keys() | new.keys() if old.get(key) != new.get(key)}
        if changed:
            self.db.execute(update(Finding).where(Finding.document_id == document.id, Finding.workspace_id == self.workspace_id, (Finding.block_id.in_(changed) | Finding.block_id.is_(None))).values(stale=True))
            self.db.execute(update(Claim).where(Claim.document_id == document.id, Claim.workspace_id == self.workspace_id, Claim.block_id.in_(changed)).values(execution="stale"))
        self.db.execute(update(Output).where(Output.document_id == document.id, Output.workspace_id == self.workspace_id).values(status="stale"))
        self._schedule_index(document, revision)
        return revision

    def edit(self, document_id: str, expected_revision_id: str, blocks: list[dict]) -> Revision:
        try:
            document = self.get(document_id, lock=True)
            if document.current_revision_id != expected_revision_id:
                raise AppError("REVISION_CONFLICT", "The document has changed; reload its current revision", 409)
            if not isinstance(blocks, list) or not blocks:
                raise AppError("EMPTY_DOCUMENT", "A document must contain at least one text block")
            previous = {block["id"]: block for block in self.revision(document).blocks}
            normalized, seen = [], set()
            for incoming in blocks:
                block_id = incoming.get("id") or str(uuid4())
                if block_id in seen or (incoming.get("id") and block_id not in previous):
                    raise AppError("INVALID_BLOCK", "Block IDs must be unique IDs from the current revision")
                seen.add(block_id)
                value = incoming.get("text")
                _check_text(value)
                block = deepcopy(previous.get(block_id, {"id": block_id, "kind": "paragraph", "section": [], "source_location": {}}))
                kind = incoming.get("kind", block["kind"])
                if kind not in {"heading", "paragraph", "list_item", "table"}:
                    raise AppError("INVALID_BLOCK", "Unsupported block kind")
                block.update(text=_clean(value), kind=kind)
                normalized.append(block)
            revision = self._save_revision(document, normalized)
            self.db.commit()
            return revision
        except Exception:
            self.db.rollback()
            raise

    def delete(self, document_id: str) -> None:
        try:
            document = self.get(document_id, lock=True)
            paths = [document.original_path, *self.db.scalars(select(Export.path).where(Export.document_id == document.id, Export.workspace_id == self.workspace_id)).all()]
            source_ids = select(Source.id).where(Source.document_id == document.id, Source.workspace_id == self.workspace_id)
            vector_ids = list(self.db.scalars(select(Chunk.vector_id).where(Chunk.workspace_id == self.workspace_id,
                or_(Chunk.document_id == document.id, Chunk.source_id.in_(source_ids)))))
            self.db.execute(delete(Chunk).where(Chunk.workspace_id == self.workspace_id,
                or_(Chunk.document_id == document.id, Chunk.source_id.in_(source_ids))))
            self.db.execute(delete(Source).where(Source.document_id == document.id, Source.workspace_id == self.workspace_id))
            self.db.delete(document)
            self.db.commit()
            self.db.expire_all()
        except Exception:
            self.db.rollback()
            raise
        if vector_ids:
            try:
                vector_store(self.workspace_id).replace(vector_ids, [])
            except AppError:
                # SQLite deletion is authoritative; recovery removes orphan vectors.
                import logging
                logging.getLogger("docagent.storage").warning("FAISS cleanup deferred after document deletion")
        for path in paths:
            remove_file(path)
