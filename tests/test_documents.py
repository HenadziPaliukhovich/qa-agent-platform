import io
import sys
import zipfile

import pytest
from docx import Document
from fastapi.testclient import TestClient
from openpyxl import Workbook
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from backend.services.qa_rag_service import app as rag_service
from backend.services.qa_rag_service import documents
from backend.services.qa_rag_service.app import chunk_text
from backend.services.qa_rag_service.documents import DocumentError, extract_text


def saved(document) -> bytes:
    data = io.BytesIO()
    document.save(data)
    return data.getvalue()


def pdf(text: str = "", password: str = "") -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(300, 300)
    font = DictionaryObject({NameObject(f"/{key}"): NameObject(f"/{value}") for key, value in (("Type", "Font"), ("Subtype", "Type1"), ("BaseFont", "Helvetica"))})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    content = DecodedStreamObject()
    content.set_data(f"BT /F1 12 Tf 20 200 Td ({text}) Tj ET".encode())
    page[NameObject("/Contents")] = writer._add_object(content)
    if password:
        writer.encrypt(password, algorithm="RC4-128")
    data = io.BytesIO()
    writer.write(data)
    return data.getvalue()


def test_docx_keeps_headings_lists_and_tables():
    document = Document()
    document.add_heading("Limits", 1)
    document.add_paragraph("The daily limit is 500 EUR.")
    document.add_paragraph("Cards", style="List Bullet")
    table = document.add_table(rows=2, cols=2)
    for cell, text in zip([cell for row in table.rows for cell in row.cells], ("Pack", "Price", "Small", "5 EUR")):
        cell.text = text
    assert extract_text("Rules.DOCX", saved(document)) == (
        "# Limits\n\nThe daily limit is 500 EUR.\n- Cards\n\nPack | Price\nPack: Small | Price: 5 EUR"
    )


def test_xlsx_names_the_columns_in_every_row():
    book = Workbook()
    book.active.title = "Cases"
    for row in (("ID", "Title", "Steps"), ("TC-1", "Buy a pack", "1. Open\n2. Pay"), (None, None, None), ("TC-2", None, "Refund")):
        book.active.append(row)
    book.create_sheet("Draft").append(["secret"])
    book["Draft"].sheet_state = "hidden"
    assert extract_text("cases.xlsx", saved(book)) == (
        "# Cases\n\nID | Title | Steps\nID: TC-1 | Title: Buy a pack | Steps: 1. Open 2. Pay\nID: TC-2 | Steps: Refund"
    )


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "cp1251"])
def test_csv_in_the_encodings_of_spreadsheets(encoding):
    data = "Номер;Название\n1;Оплата картой\n2;Возврат средств".encode(encoding)
    assert extract_text("кейсы.csv", data) == "Номер | Название\nНомер: 1 | Название: Оплата картой\nНомер: 2 | Название: Возврат средств"


@pytest.mark.parametrize("name, text, expected", [
    ("api.csv", "ID;URL;Note\n" + "1;https://api.example.com/v1/payments?lang=en;Готово\n" * 20, "Note: Готово"),
    ("wiki.html", "<p class='wiki-content' style='margin:0'>Лимит</p>" * 20, "Лимит"),
])
def test_russian_windows_files_with_little_text(name, text, expected):
    assert expected in extract_text(name, text.encode("cp1251"))


def test_western_windows_files():
    assert extract_text("menu.txt", "Café, déjà vu, Größe über 5 €".encode("cp1252")) == "Café, déjà vu, Größe über 5 €"


def test_pdf_text():
    assert extract_text("spec.pdf", pdf("The daily purchase limit is 500 EUR")) == "The daily purchase limit is 500 EUR"


@pytest.mark.parametrize("name, data, message", [
    ("scan.pdf", pdf(), "OCR"),
    ("locked.pdf", pdf("The daily purchase limit is 500 EUR", "pass"), "password"),
    ("broken.pdf", b"not a pdf at all", "damaged"),
    ("fake.docx", b"PK\x03\x04 nothing", "damaged"),
    ("old.doc", b"\xd0\xcf\x11\xe0", "Save the document as DOCX"),
    ("x.exe", b"MZ\x00\x00", "not a text file"), ("firmware.bin", b"\x7fELF\x02\x01\x01\x00\x00", "not a text file"),
    ("photo.png", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\xff\xfe", "not a text file"),
    ("empty.md", b" \n ", "no text"),
])
def test_unreadable_files_explain_what_to_do(name, data, message):
    with pytest.raises(DocumentError, match=message):
        extract_text(name, data)


def test_an_archive_that_unpacks_into_gigabytes_is_refused(monkeypatch):
    monkeypatch.setattr(documents, "MAX_UNPACKED_BYTES", 1000)
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("xl/workbook.xml", b"0" * 100_000)
    for name in ("bomb.xlsx", "bomb.docx"):
        with pytest.raises(DocumentError, match="too large after unpacking"):
            extract_text(name, data.getvalue())


def test_size_limits(monkeypatch):
    monkeypatch.setattr(documents, "MAX_FILE_BYTES", 10)
    with pytest.raises(DocumentError, match="larger than"):
        extract_text("a.txt", b"0" * 11)
    monkeypatch.setattr(documents, "MAX_TEXT_LENGTH", 5)
    with pytest.raises(DocumentError, match="longer than"):
        extract_text("a.txt", b"0" * 9)


def test_fragments_repeat_the_heading_of_their_section():
    paragraphs = [f"Rule {number}. " + "The limit applies to every purchase of the player. " * 8 for number in range(12)]
    chunks = chunk_text("## Limits\n\n" + "\n\n".join(paragraphs))
    assert len(chunks) > 3
    assert all(chunk.startswith("## Limits") and len(chunk) <= 1500 for chunk in chunks)
    assert all(any(f"Rule {number}." in chunk for chunk in chunks) for number in range(12))


def test_a_long_line_is_split():
    chunks = chunk_text("word " * 2000)
    assert len(chunks) > 5 and max(map(len, chunks)) <= 1500


def changed_archive(data: bytes, name: str, old: bytes, new: bytes) -> bytes:
    """The Office file with one replacement in one of its parts."""
    result = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(result, "w", zipfile.ZIP_DEFLATED) as target:
        for item in source.namelist():
            content = source.read(item)
            if item == name:
                assert old in content
                content = content.replace(old, new, 1)
            target.writestr(item, content)
    return result.getvalue()


def test_one_stray_cell_does_not_make_a_million_rows():
    book = Workbook()
    book.active.title = "Limits"
    book.active["A1"], book.active["A2"], book.active["XFD1048576"] = "Limit", "500 EUR", "x"
    assert documents.extract_text_safely("limits.xlsx", saved(book)) == "# Limits\n\nLimit\nLimit: 500 EUR\nx"


def test_a_wrong_size_in_a_sheet_hides_no_rows():
    book = Workbook()
    for row in (("ID", "Title"), ("TC-1", "Pay")):
        book.active.append(row)
    data = changed_archive(saved(book), "xl/worksheets/sheet1.xml", b'ref="A1:B2"', b'ref="A1"')
    assert "ID: TC-1 | Title: Pay" in extract_text("cases.xlsx", data)


def test_a_long_column_name_is_not_repeated_without_a_limit(monkeypatch):
    monkeypatch.setattr(documents, "MAX_TEXT_LENGTH", 10_000)
    lines = documents._table([["name " * 200], *(["1"] for _ in range(1000))])
    assert len(lines) < 20


def test_files_that_need_too_much_are_given_up(monkeypatch):
    monkeypatch.setattr(documents, "READ_TIMEOUT_SECONDS", 11)
    with pytest.raises(DocumentError, match="could not be read in"):
        documents.extract_text_safely("page.html", b"<script " * 200_000)


@pytest.mark.skipif(sys.platform != "linux", reason="other systems do not limit the memory of a process")
def test_files_that_need_too_much_memory_are_given_up():
    document = Document()
    document.add_table(rows=1, cols=1).rows[0].cells[0].text = "x"
    data = changed_archive(saved(document), "word/document.xml", b"<w:tcPr>", b'<w:tcPr><w:gridSpan w:val="300000000"/>')
    with pytest.raises(DocumentError, match="too much memory"):
        documents.extract_text_safely("table.docx", data)


def test_the_separate_process_explains_errors_and_keeps_the_text():
    assert documents.extract_text_safely("Правила.TXT", "Лимит 500 EUR".encode("cp1251")) == "Лимит 500 EUR"
    with pytest.raises(DocumentError, match="Save the document as DOCX"):
        documents.extract_text_safely("old.doc", b"x")


@pytest.fixture
def rag(db, monkeypatch):
    monkeypatch.setattr(rag_service, "get_conn", db)
    return TestClient(rag_service.app)


def test_a_newer_version_of_a_document_is_not_overwritten(rag, db):
    db.answer("update knowledge_documents", [])
    db.answer("select version from knowledge_documents", [(3,)])
    body = {"title": "Limits", "content": "x", "base_version": 2}
    response = rag.put("/api/knowledge/documents/doc-1", json=body)
    assert (response.status_code, response.json()["detail"]["error"]["code"]) == (409, "version_conflict")
    assert db.executed("version = coalesce(%s, version)")[0][-1] == 2

    db.answer("select domain_id, status", [("dom-1", "active")])
    db.answer("update domain_context_files", [])
    db.answer("select context_file_id", [("ctx-1", "dom-1", "Limits", None, "text/plain", None, [], 3, "active", None, None, "y")])
    response = rag.put("/api/domains/dom-1/context-files/ctx-1", json={"title": "Limits", "raw_content": "x", "base_version": 2})
    assert (response.status_code, response.json()["detail"]["error"]["code"]) == (409, "version_conflict")
    assert not db.executed("delete from")
