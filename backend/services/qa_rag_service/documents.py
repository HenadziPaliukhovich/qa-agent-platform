"""Text of the files that people have: PDF, DOCX, XLSX, CSV, Markdown and other text files."""
from __future__ import annotations

import csv
import io
import re
import subprocess
import sys
import threading
import zipfile
from pathlib import Path, PurePath
from typing import Iterable

MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_TEXT_LENGTH = 2_000_000
MAX_PDF_PAGES = 1000
# Office files are archives; a small one can unpack into gigabytes.
MAX_UNPACKED_BYTES = 150 * 1024 * 1024
# A small file can also need any amount of time or memory, so files are read in a separate process with these limits.
# The time, twice for a file that waits, is within the timeout of the console; the memory below the limit of the container.
READ_TIMEOUT_SECONDS = 60
READ_MEMORY_BYTES = 400 * 1024 * 1024

NOT_TEXT = "This is not a text file. Supported: PDF, DOCX, XLSX, CSV, Markdown and other text files"
PROGRAMS = {".exe", ".dll", ".msi", ".scr", ".dmg", ".pkg", ".apk", ".jar", ".zip", ".rar", ".7z", ".gz", ".tar"}
OLD_OFFICE = {".doc": "DOCX", ".xls": "XLSX", ".rtf": "DOCX", ".odt": "DOCX", ".ods": "XLSX", ".ppt": "PDF", ".pptx": "PDF"}


class DocumentError(ValueError):
    """The file cannot be read; the text of the error is for the user."""


def _clean(text: str) -> str:
    # Postgres stores no zero bytes.
    text = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n").replace("\u00ad", "").replace("\u00a0", " ")
    text = "\n".join(line.rstrip(" \t") for line in text.split("\n"))
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _decode(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    start = data[:4096]
    # Zero bytes alone can be UTF-16 without its mark.
    if b"\x00" in start and re.search(rb"[\x01-\x08\x0e-\x1a]", start):
        raise DocumentError(NOT_TEXT)
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    if b"\x00" in start:
        raise DocumentError(NOT_TEXT)
    # Files of older Windows programs. Cyrillic letters fill the upper half of the code page and stand side by side,
    # accents stand alone. Counted without the rest of the file, which can be mostly tags, links and numbers.
    upper = sum(byte >= 0xC0 for byte in data)
    side_by_side = sum(len(run) for run in re.findall(rb"[\xc0-\xff]{2,}", data))
    return data.decode("cp1251" if side_by_side > upper / 2 else "cp1252", errors="replace")


def _table(rows: Iterable[Iterable]) -> list[str]:
    """Each row becomes a line that names its columns, so a fragment of a long table still makes sense."""
    lines, header, length = [], None, 0
    for row in rows:
        if length > MAX_TEXT_LENGTH:
            break
        cells = ["" if cell is None else " ".join(str(cell).split()) for cell in row]
        if not any(cells):
            continue
        if header is None:
            header = cells
            lines.append(" | ".join(cell for cell in cells if cell))
            length += len(lines[-1])
            continue
        named = []
        for index, cell in enumerate(cells):
            if cell:
                name = header[index] if index < len(header) else ""
                named.append(f"{name}: {cell}" if name else cell)
        lines.append(" | ".join(named))
        length += len(lines[-1])
    return lines


def _read_pdf(data: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(""):
        raise DocumentError("The PDF is protected with a password. Save a copy without it")
    if len(reader.pages) > MAX_PDF_PAGES:
        raise DocumentError(f"The PDF has {len(reader.pages)} pages, the limit is {MAX_PDF_PAGES}. Split it")
    pages, length = [], 0
    for page in reader.pages:
        pages.append(page.extract_text() or "")
        length += len(pages[-1])
        if length > MAX_TEXT_LENGTH:
            break
    text = "\n\n".join(pages)
    if len(re.findall(r"\w", text)) < 20:
        raise DocumentError("The PDF has no text, it is probably a scan. Recognize its text first (OCR)")
    # Join words that were split at the end of a line.
    return re.sub(r"(\w)-\n(\w)", r"\1\2", text)


def _check_archive(data: bytes) -> None:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if sum(item.file_size for item in archive.infolist()) > MAX_UNPACKED_BYTES:
            raise DocumentError("The file is too large after unpacking")


def _read_docx(data: bytes) -> str:
    from docx import Document
    from docx.table import Table

    _check_archive(data)
    def cell_texts(row) -> list[str]:
        # A merged cell is repeated for every column that it covers.
        cells = row.cells
        return [cell.text for index, cell in enumerate(cells) if index == 0 or cell._tc is not cells[index - 1]._tc]

    parts = []
    for block in Document(io.BytesIO(data)).iter_inner_content():
        if isinstance(block, Table):
            parts.append("\n".join(_table(map(cell_texts, block.rows))))
        elif block.text.strip():
            style = (block.style.name if block.style else "") or ""
            level = re.fullmatch(r"Heading (\d)", style)
            prefix = "#" * int(level.group(1)) + " " if level else "- " if style.startswith("List") else ""
            parts.append(prefix + block.text.strip())
    return "\n\n".join(parts).replace("\n\n- ", "\n- ")


def _read_xlsx(data: bytes) -> str:
    from openpyxl import load_workbook

    _check_archive(data)
    workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    parts = []
    for sheet in workbook.worksheets:
        if sheet.sheet_state != "visible":
            continue
        # The size that the file claims can be wrong, or a million empty rows up to one stray cell.
        sheet.reset_dimensions()
        lines = _table(sheet.iter_rows(values_only=True))
        if lines:
            parts.append(f"# {sheet.title}\n\n" + "\n".join(lines))
    workbook.close()
    return "\n\n".join(parts)


def _read_csv(data: bytes) -> str:
    text = _decode(data)
    try:
        dialect = csv.Sniffer().sniff(text[:20000], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    return "\n".join(_table(csv.reader(io.StringIO(text), dialect)))


def _read_html(data: bytes) -> str:
    from html import unescape

    text = re.sub(r"(?is)<(script|style|head)\b.*?</\1>", " ", _decode(data))
    text = re.sub(r"(?i)<(br|/p|/div|/li|/tr|/h\d)\b[^>]*>", "\n", text)
    return unescape(re.sub(r"<[^>]+>", " ", text))


READERS = {
    ".pdf": _read_pdf, ".docx": _read_docx, ".xlsx": _read_xlsx, ".xlsm": _read_xlsx, ".csv": _read_csv, ".tsv": _read_csv,
    ".html": _read_html, ".htm": _read_html,
}


def extract_text(file_name: str, data: bytes) -> str:
    suffix = PurePath(file_name).suffix.lower()
    if len(data) > MAX_FILE_BYTES:
        raise DocumentError(f"The file is larger than {MAX_FILE_BYTES // 1024 // 1024} MB")
    if suffix in OLD_OFFICE:
        raise DocumentError(f"{suffix} files are not supported. Save the document as {OLD_OFFICE[suffix]}")
    if suffix in PROGRAMS:
        raise DocumentError(NOT_TEXT)
    reader = READERS.get(suffix, _decode)
    try:
        text = _clean(reader(data))
    except (DocumentError, MemoryError):
        raise
    except Exception as error:
        raise DocumentError(f"The file is damaged or is not a real {suffix or 'text'} file") from error
    if not text:
        raise DocumentError("The file has no text")
    if len(text) > MAX_TEXT_LENGTH:
        raise DocumentError(f"The text is longer than {MAX_TEXT_LENGTH:,} characters. Split the file")
    return text


EXIT_UNREADABLE = 3
_one_file_at_a_time = threading.Lock()


def extract_text_safely(file_name: str, data: bytes) -> str:
    """extract_text in a separate process, so a difficult file cannot stop the service."""
    command = [sys.executable, "-m", "backend.services.qa_rag_service.documents", PurePath(file_name).suffix.replace("\x00", "")]
    if not _one_file_at_a_time.acquire(timeout=READ_TIMEOUT_SECONDS - 10):
        raise DocumentError("Other files are being read. Try again in a minute")
    try:
        result = subprocess.run(
            command, input=data, capture_output=True, timeout=READ_TIMEOUT_SECONDS, cwd=Path(__file__).resolve().parents[3],
        )
    except subprocess.TimeoutExpired as error:
        raise DocumentError(
            f"The file could not be read in {READ_TIMEOUT_SECONDS} seconds. Split it or save it in another format",
        ) from error
    finally:
        _one_file_at_a_time.release()
    text = result.stdout.decode("utf-8")
    if result.returncode == EXIT_UNREADABLE:
        raise DocumentError(text)
    if result.returncode:
        raise DocumentError("The file needs too much memory. Split it or save it in another format")
    return text


def _main() -> None:
    import resource

    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (READ_MEMORY_BYTES, READ_MEMORY_BYTES))
    code = 0
    try:
        text = extract_text(f"file{sys.argv[1]}", sys.stdin.buffer.read())
    except DocumentError as error:
        text, code = str(error), EXIT_UNREADABLE
    sys.stdout.buffer.write(text.encode("utf-8", errors="replace"))
    sys.stdout.flush()
    sys.exit(code)


if __name__ == "__main__":
    _main()
