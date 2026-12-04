"""Revision-scoped exact cosine and lexical retrieval."""
from hashlib import sha256
from collections import Counter
import json
import logging
import math
import re
import time
from sqlalchemy import and_, or_, select, delete

from docagent.core.errors import AppError, inaccessible
from docagent.integrations.embedding import E5Embedder
from docagent.integrations.vector_store import vector_id_for, vector_store
from docagent.models.tables import Chunk, Document, Revision, Source, Evidence, uid

CHUNK_CONFIG = {"tokens": 350, "overlap": 40, "version": 3}
logger = logging.getLogger("docagent.retrieval")


def chunk_blocks(blocks, tokenizer=None, max_tokens=350, overlap=40):
    if tokenizer is None or max_tokens <= 0 or not 0 <= overlap < max_tokens:
        raise ValueError("Tokenizer and valid chunk sizes required")
    result = []
    for block in blocks:
        text = block["text"]
        offsets = [(start, end) for start, end in tokenizer.offsets(text) if end > start]
        position = 0
        while position < len(offsets):
            end_token = min(position + max_tokens, len(offsets))
            start = 0 if position == 0 else offsets[position][0]
            end = len(text) if end_token == len(offsets) else offsets[end_token - 1][1]
            result.append({"text": text[start:end], "block_ids": [block["id"]],
                           "start": start, "end": end})
            if end_token == len(offsets):
                break
            position = end_token - overlap
    return result


def bm25_rank(chunks, query, limit):
    terms = re.findall(r"\w+", query.casefold())
    if not terms or not chunks:
        return []
    documents = [Counter(re.findall(r"\w+", chunk.text.casefold())) for chunk in chunks]
    lengths = [sum(counts.values()) for counts in documents]
    average = sum(lengths) / len(lengths) or 1
    document_frequency = Counter(term for counts in documents for term in counts)
    scores = []
    for chunk, counts, length in zip(chunks, documents, lengths, strict=True):
        score = 0.0
        for term in set(terms):
            frequency = counts[term]
            if frequency:
                idf = math.log(1 + (len(chunks) - document_frequency[term] + 0.5) / (document_frequency[term] + 0.5))
                score += idf * frequency * 2.2 / (frequency + 1.2 * (0.25 + 0.75 * length / average))
        if score:
            scores.append((score, chunk))
    return [chunk for _score, chunk in sorted(scores, key=lambda item: item[0], reverse=True)[:limit]]


def reciprocal_rank_fusion(rankings, k=60):
    scores = {}
    for ranking in rankings:
        for rank, key in enumerate(dict.fromkeys(ranking), 1):
            scores[key] = scores.get(key, 0) + 1 / (k + rank)
    return sorted(scores, key=lambda key: -scores[key])


class KnowledgeService:
    def __init__(self, db, workspace_id, embedder=None, publish_guard=None):
        self.db, self.workspace_id = db, workspace_id
        self.embedder = embedder or E5Embedder()
        self.publish_guard = publish_guard

    def _revision(self, document_id, revision_id):
        doc = self.db.scalar(select(Document).where(Document.id == document_id,
                            Document.workspace_id == self.workspace_id))
        if not doc:
            raise inaccessible()
        revision = self.db.scalar(select(Revision).where(Revision.id == revision_id,
                                 Revision.document_id == document_id))
        if not revision:
            raise inaccessible()
        if doc.current_revision_id != revision_id:
            raise AppError("STALE_REVISION", "Retrieval requires the current revision", 409)
        return doc, revision

    def index(self, document_id, revision_id):
        started = time.monotonic()
        doc, revision = self._revision(document_id, revision_id)
        blocks = revision.blocks
        self.db.rollback()  # Do not hold a database transaction during model loading/inference.
        pieces = chunk_blocks(blocks, self.embedder)
        vectors = self.embedder.encode([p["text"] for p in pieces]) if pieces else []
        doc, revision = self._revision(document_id, revision_id)
        if self.publish_guard is not None:
            self.publish_guard(self.db)
        self.db.refresh(doc)
        if doc.current_revision_id != revision_id:
            raise AppError("STALE_REVISION", "Document changed during indexing", 409)
        old_ids = list(self.db.scalars(select(Chunk.vector_id).where(Chunk.document_id == document_id,
            Chunk.source_kind == "document", Chunk.workspace_id == self.workspace_id)))
        self.db.execute(delete(Chunk).where(Chunk.document_id == document_id, Chunk.source_kind == "document",
                                          Chunk.workspace_id == self.workspace_id))
        additions, descriptions = [], {}
        for piece, vector in zip(pieces, vectors, strict=True):
            chunk = Chunk(id=uid(), workspace_id=self.workspace_id, source_kind="document",
                document_id=document_id, revision_id=revision_id, block_ids=piece["block_ids"],
                text=piece["text"], content_hash=sha256(piece["text"].encode()).hexdigest(),
                embedding_model=self.embedder.model_id,
                chunk_config={**CHUNK_CONFIG, "start": piece["start"], "end": piece["end"]})
            chunk.vector_id = vector_id_for(chunk.id)
            additions.append((chunk.vector_id, vector))
            descriptions[chunk.vector_id] = {"revision_id": revision_id, "model_id": self.embedder.model_id,
                                             "content_hash": chunk.content_hash}
            self.db.add(chunk)
        doc.indexing_state = "pending"
        self.db.commit()
        if self.publish_guard is not None:
            self.publish_guard(self.db)
        self._revision(document_id, revision_id)
        vector_store(self.workspace_id).replace(old_ids, additions, descriptions)
        self.db.commit()
        if self.publish_guard is not None:
            self.publish_guard(self.db)
        doc, _ = self._revision(document_id, revision_id)
        current_chunks = list(self.db.scalars(select(Chunk).where(Chunk.document_id == document_id,
            Chunk.revision_id == revision_id, Chunk.source_kind == "document")))
        vector_store(self.workspace_id).search_allowed(vectors[0] if vectors else [0.0] * 384,
                                                       current_chunks, len(current_chunks))
        doc.indexing_state = "ready"
        self.db.commit()
        logger.info(json.dumps({"event": "document_indexed", "workspace_id": self.workspace_id,
            "document_id": document_id, "revision_id": revision_id, "chunks": len(pieces),
            "elapsed_ms": int((time.monotonic() - started) * 1000)}))
        return {"document_id": document_id, "revision_id": revision_id, "chunks": len(pieces)}

    def _source(self, source_id):
        statement = select(Source).where(Source.id == source_id, or_(
            and_(Source.workspace_id == self.workspace_id, Source.workspace_id.is_not(None)),
            and_(Source.workspace_id.is_(None), Source.kind == "museum_reference")))
        source = self.db.scalar(statement)
        if source is None:
            raise inaccessible()
        return source

    def index_source(self, source_id):
        """Index an already-published immutable source snapshot in a separate indexing step.

        Call this after fenced run publication, never from inside the publication transaction.
        """
        started = time.monotonic()
        source = self._source(source_id)
        text, content_hash = source.text, source.content_hash
        if sha256(text.encode()).hexdigest() != content_hash:
            raise AppError("INVALID_SOURCE", "Source snapshot hash mismatch", 422)
        self.db.rollback()
        pieces = chunk_blocks([{"id": source_id, "text": text}], self.embedder)
        vectors = self.embedder.encode([p["text"] for p in pieces]) if pieces else []
        source = self._source(source_id)
        if source.content_hash != content_hash or source.text != text:
            raise AppError("STALE_SOURCE", "Source snapshot changed during indexing", 409)
        if self.publish_guard is not None:
            self.publish_guard(self.db)
        old_ids = list(self.db.scalars(select(Chunk.vector_id).where(Chunk.source_id == source_id)))
        self.db.execute(delete(Chunk).where(Chunk.source_id == source_id))
        additions, descriptions = [], {}
        index_key = source.workspace_id
        for piece, vector in zip(pieces, vectors, strict=True):
            chunk = Chunk(id=uid(), workspace_id=source.workspace_id, source_kind=source.kind,
                document_id=source.document_id, revision_id=None, source_id=source_id,
                block_ids=piece["block_ids"], text=piece["text"],
                content_hash=sha256(piece["text"].encode()).hexdigest(),
                embedding_model=self.embedder.model_id,
                chunk_config={**CHUNK_CONFIG, "start": piece["start"], "end": piece["end"]})
            chunk.vector_id = vector_id_for(chunk.id)
            additions.append((chunk.vector_id, vector))
            descriptions[chunk.vector_id] = {"revision_id": None, "model_id": self.embedder.model_id,
                                             "content_hash": chunk.content_hash}
            self.db.add(chunk)
        self.db.commit()
        if self.publish_guard is not None:
            self.publish_guard(self.db)
        source = self._source(source_id)
        if source.content_hash != content_hash or source.text != text:
            raise AppError("STALE_SOURCE", "Source changed before vector publication", 409)
        vector_store(index_key).replace(old_ids, additions, descriptions)
        self.db.commit()
        logger.info(json.dumps({"event": "source_indexed", "workspace_id": index_key,
            "source_id": source_id, "chunks": len(pieces),
            "elapsed_ms": int((time.monotonic() - started) * 1000)}))
        return {"source_id": source_id, "chunks": len(pieces)}

    def ingest_reference(self, title, text, identity):
        """Trusted administrative ingestion. A service with workspace_id=None grants shared visibility.

        No visitor route may expose this operation. Identity identifies a museum snapshot;
        changed content creates another immutable source instead of rewriting old citations.
        """
        if self.workspace_id is not None:
            raise AppError("TRUSTED_INGESTION_REQUIRED", "Shared references require administrative ingestion", 403)
        if not title.strip() or not identity.strip() or not text.strip() or len(text) > 1000000:
            raise AppError("VALIDATION_ERROR", "A title, snapshot identity and up to one million text characters are required", 422)
        content_hash = sha256(text.encode()).hexdigest()
        source = self.db.scalar(select(Source).where(Source.workspace_id.is_(None),
            Source.kind == "museum_reference", Source.url == identity, Source.content_hash == content_hash))
        if source is None:
            source = Source(workspace_id=None, document_id=None, kind="museum_reference", url=identity,
                            title=title, text=text, content_hash=content_hash)
            self.db.add(source)
            self.db.flush()
            self.db.add(Evidence(source_id=source.id, quote=text[:4000], start=0, end=min(4000, len(text))))
            self.db.commit()
        source_id = source.id
        self.db.rollback()
        return self.index_source(source_id)

    def retrieve(self, document_id, revision_id, query, limit=8):
        started = time.monotonic()
        doc, _ = self._revision(document_id, revision_id)
        if doc.indexing_state != "ready":
            raise AppError("INDEX_NOT_READY", "Document indexing has not completed", 409)
        if not query.strip() or not 1 <= limit <= 30:
            raise AppError("VALIDATION_ERROR", "A query and limit between 1 and 30 are required", 422)
        self.db.rollback()
        vector = self.embedder.encode([query], query=True)[0]
        self._revision(document_id, revision_id)
        allowed_source = select(Source.id).where(or_(
            and_(Source.workspace_id == self.workspace_id, Source.document_id == document_id),
            and_(Source.workspace_id.is_(None), Source.kind == "museum_reference")))
        current = select(Document.id).where(Document.id == document_id,
            Document.workspace_id == self.workspace_id,
            Document.current_revision_id == revision_id).exists()
        scope = and_(current, Chunk.embedding_model == self.embedder.model_id, or_(
            and_(Chunk.workspace_id == self.workspace_id, Chunk.document_id == document_id,
                 Chunk.revision_id == revision_id, Chunk.source_kind == "document"),
            and_(Chunk.source_id.in_(allowed_source), Chunk.source_kind.in_(["external", "museum_reference"]))))
        allowed = list(self.db.scalars(select(Chunk).where(scope)))
        private = [chunk for chunk in allowed if chunk.workspace_id == self.workspace_id]
        shared = [chunk for chunk in allowed if chunk.workspace_id is None]
        hits = vector_store(self.workspace_id).search_allowed(vector, private, len(private))
        hits += vector_store(None).search_allowed(vector, shared, len(shared)) if shared else []
        semantic = [chunk for chunk, _score in sorted(hits, key=lambda item: item[1], reverse=True)[:limit * 3]]
        lexical = bm25_rank(allowed, query, limit * 3)
        records = {c.id: c for c in semantic + lexical}
        source_ids = {chunk.source_id for chunk in records.values() if chunk.source_id is not None}
        evidence_ids = {}
        if source_ids:
            for evidence_id, source_id in self.db.execute(select(Evidence.id, Evidence.source_id)
                    .where(Evidence.source_id.in_(source_ids))).all():
                evidence_ids.setdefault(source_id, []).append(evidence_id)
        result, seen = [], set()
        for key in reciprocal_rank_fusion([[c.id for c in semantic], [c.id for c in lexical]]):
            c = records[key]
            identity = (c.source_id or c.document_id, c.content_hash)
            if identity in seen:
                continue
            seen.add(identity)
            result.append({"chunk_id": c.id, "text": c.text, "block_ids": c.block_ids,
                "source_kind": c.source_kind, "source_id": c.source_id,
                "evidence_ids": evidence_ids.get(c.source_id, []),
                "document_id": c.document_id, "revision_id": c.revision_id,
                "locator": c.chunk_config})
            if len(result) == limit:
                break
        logger.info(json.dumps({"event": "retrieval_completed", "workspace_id": self.workspace_id,
            "document_id": document_id, "revision_id": revision_id, "semantic_candidates": len(semantic),
            "bm25_candidates": len(lexical), "results": len(result),
            "elapsed_ms": int((time.monotonic() - started) * 1000)}))
        return result
