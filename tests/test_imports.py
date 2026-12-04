from io import BytesIO
from zipfile import ZipFile, ZIP_DEFLATED

import pytest
from docx import Document
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from docagent.core.config import settings
from docagent.core.errors import AppError
from docagent.services.documents import extract_upload
from docagent.integrations.storage import save_file, read_file, remove_file


def test_txt_docx_and_pdf_converge_on_blocks():
    doc = Document()
    doc.add_paragraph("Hello museum.")
    docx = BytesIO()
    doc.save(docx)
    writer = PdfWriter()
    page = writer.add_blank_page(width=400, height=400)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"), NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})})
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 20 350 Td (Hello museum.) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    pdf = BytesIO()
    writer.write(pdf)
    for name, payload in [("note.txt", b"Hello museum."), ("note.docx", docx.getvalue()), ("note.pdf", pdf.getvalue())]:
        text, blocks = extract_upload(name, payload)
        assert text == "Hello museum."
        assert blocks[0]["text"] == "Hello museum."
        assert blocks[0]["source_location"]["paragraph"] == 1


@pytest.mark.parametrize("filename,payload,code", [("file.exe", b"test", "UNSUPPORTED_CONTENT"), ("empty.txt", b" \n", "EMPTY_DOCUMENT"), ("bad.txt", b"\xff\xff", "UNREADABLE_DOCUMENT"), ("bad.pdf", b"not PDF", "UNREADABLE_DOCUMENT")])
def test_invalid_imports_have_typed_errors(filename, payload, code):
    with pytest.raises(AppError) as exc:
        extract_upload(filename, payload)
    assert exc.value.code == code


def test_scanned_pdf_and_page_limit_are_explicit(monkeypatch):
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    data = BytesIO()
    writer.write(data)
    with pytest.raises(AppError) as exc:
        extract_upload("scan.pdf", data.getvalue())
    assert exc.value.code == "SCANNED_PDF"
    monkeypatch.setattr(settings(), "max_pdf_pages", 1)
    writer.add_blank_page(width=100, height=100)
    data = BytesIO()
    writer.write(data)
    with pytest.raises(AppError) as exc:
        extract_upload("long.pdf", data.getvalue())
    assert exc.value.code == "PDF_PAGE_LIMIT"


def test_encrypted_pdf_is_rejected():
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.encrypt("secret")
    data = BytesIO()
    writer.write(data)
    with pytest.raises(AppError) as exc:
        extract_upload("encrypted.pdf", data.getvalue())
    assert exc.value.code == "ENCRYPTED_DOCUMENT"


def test_upload_and_expanded_content_limits(monkeypatch):
    monkeypatch.setattr(settings(), "max_upload_mb", 1)
    with pytest.raises(AppError) as exc:
        extract_upload("large.txt", b"a" * (1024 * 1024 + 1))
    assert exc.value.code == "UPLOAD_TOO_LARGE"
    monkeypatch.setattr(settings(), "max_extracted_tokens", 4)
    with pytest.raises(AppError) as exc:
        extract_upload("dense.txt", b"This input exceeds the token budget.")
    assert exc.value.code == "EXTRACTED_CONTENT_TOO_LARGE"


def test_docx_decompression_guard(monkeypatch):
    data = BytesIO()
    with ZipFile(data, "w", ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", "x" * (3 * 1024 * 1024))
    monkeypatch.setattr(settings(), "max_decompressed_mb", 1)
    with pytest.raises(AppError) as exc:
        extract_upload("bomb.docx", data.getvalue())
    assert exc.value.code == "DECOMPRESSION_LIMIT"


def test_storage_preserves_original_bytes_and_blocks_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(settings(), "docagent_storage_dir", str(tmp_path))
    original = b"Line one\r\nCafe\xcc\x81\x00"
    key = save_file(original, ".txt")
    assert read_file(key) == original
    with pytest.raises(AppError):
        read_file("../outside.txt")
    remove_file(key)
    with pytest.raises(AppError) as exc:
        read_file(key)
    assert exc.value.code == "INACCESSIBLE_RESOURCE"


def test_parser_processing_deadline_is_enforced(monkeypatch):
    document = Document()
    document.add_paragraph("Museum text.")
    data = BytesIO()
    document.save(data)
    monkeypatch.setattr(settings(), "extraction_timeout_seconds", 0.000001)
    with pytest.raises(AppError) as exc:
        extract_upload("deadline.docx", data.getvalue())
    assert exc.value.code == "EXTRACTION_TIMEOUT"


def test_pdf_decompression_limit_is_enforced(monkeypatch):
    writer = PdfWriter()
    page = writer.add_blank_page(width=100, height=100)
    stream = DecodedStreamObject()
    stream.set_data(b" " * (2 * 1024 * 1024))
    page[NameObject("/Contents")] = writer._add_object(stream.flate_encode())
    data = BytesIO()
    writer.write(data)
    monkeypatch.setattr(settings(), "max_decompressed_mb", 1)
    with pytest.raises(AppError) as exc:
        extract_upload("compressed.pdf", data.getvalue())
    assert exc.value.code == "DECOMPRESSION_LIMIT"


@pytest.mark.parametrize("value", ["Binary\x01text", "Invalid\ud800unicode"])
def test_unreadable_text_has_a_typed_error(value):
    from docagent.services.documents import normalize_text
    with pytest.raises(AppError) as exc:
        normalize_text(value, "text")
    assert exc.value.code == "UNREADABLE_DOCUMENT"


def test_docx_keeps_heading_list_and_table_order():
    document = Document()
    document.add_heading("Museum", 1)
    document.add_heading("Impact", 2)
    document.add_paragraph("A milestone.", style="List Bullet")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Year"
    table.cell(0, 1).text = "2035 proposal"
    document.add_paragraph("The project remains proposed.")
    data = BytesIO()
    document.save(data)
    text, blocks = extract_upload("structured.docx", data.getvalue())
    assert [block["kind"] for block in blocks] == ["heading", "heading", "list_item", "table", "paragraph"]
    assert blocks[2]["section"] == ["Museum", "Impact"]
    assert blocks[3]["source_location"] == {"table": 1, "row": 1}
    assert text[blocks[3]["start"]:blocks[3]["end"]] == "Year | 2035 proposal"
