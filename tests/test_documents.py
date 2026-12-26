import io
import zipfile

import pytest
from docx import Document
from openpyxl import Workbook
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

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


def test_pdf_text():
    assert extract_text("spec.pdf", pdf("The daily purchase limit is 500 EUR")) == "The daily purchase limit is 500 EUR"


@pytest.mark.parametrize("name, data, message", [
    ("scan.pdf", pdf(), "OCR"),
    ("locked.pdf", pdf("The daily purchase limit is 500 EUR", "pass"), "password"),
    ("broken.pdf", b"not a pdf at all", "damaged"),
    ("fake.docx", b"PK\x03\x04 nothing", "damaged"),
    ("old.doc", b"\xd0\xcf\x11\xe0", "Save the document as DOCX"),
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
