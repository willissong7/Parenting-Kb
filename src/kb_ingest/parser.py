"""Multi-format document parser with PDF TOC extraction and table protection."""

from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
from typing import Optional

from bs4 import BeautifulSoup
import docx
import ebooklib
from ebooklib import epub
import fitz  # PyMuPDF

SUPPORTED_EXTENSIONS = {".pdf", ".epub", ".md", ".markdown", ".txt", ".docx"}


@dataclass
class ParsedBlock:
    """Normalized structural block extracted from a document."""

    chapter_path: str
    text: str
    page_number: Optional[int] = None
    is_table: bool = False


def compute_file_doc_id(file_path: Path) -> str:
    """Compute SHA-256 digest of file bytes as stable doc_id."""
    hasher = hashlib.sha256()
    with file_path.open("rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            hasher.update(block)
    return hasher.hexdigest()


def clean_text(text: str) -> str:
    """Normalize whitespace and collapse excessive blank lines."""
    lines = [line.strip() for line in text.replace("\r\n", "\n").split("\n")]
    cleaned = "\n".join(line for line in lines if line)
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def _table_to_markdown(rows: list[list[Optional[str]]]) -> str:
    """Convert extracted PDF table rows into a compact Markdown table."""
    clean_rows = [
        [re.sub(r"\s+", " ", (cell or "").strip()) for cell in row]
        for row in rows
        if any(cell and cell.strip() for cell in row)
    ]
    if not clean_rows:
        return ""
    col_count = max(len(r) for r in clean_rows)
    normalized = [r + [""] * (col_count - len(r)) for r in clean_rows]

    header = "| " + " | ".join(normalized[0]) + " |"
    sep = "| " + " | ".join("---" for _ in range(col_count)) + " |"
    body = ["| " + " | ".join(r) + " |" for r in normalized[1:]]
    return "\n".join([header, sep, *body])


def _parse_pdf(file_path: Path) -> list[ParsedBlock]:
    blocks: list[ParsedBlock] = []
    with fitz.open(file_path) as doc:
        toc = doc.get_toc() or []
        page_chapters: dict[int, str] = {}
        chapter_stack: list[tuple[int, str]] = []
        for level, title, page_no in toc:
            clean_title = title.strip()
            chapter_stack[:] = [(lvl, t) for lvl, t in chapter_stack if lvl < level]
            chapter_stack.append((level, clean_title))
            if page_no >= 1:
                page_chapters[page_no] = " > ".join(t for _, t in chapter_stack)

        current_chapter = ""
        for page_idx, page in enumerate(doc, start=1):
            if page_idx in page_chapters:
                current_chapter = page_chapters[page_idx]

            # Extract tables first so they stay intact
            table_texts: list[str] = []
            try:
                finder = page.find_tables()
                for tbl in getattr(finder, "tables", []):
                    md = _table_to_markdown(tbl.extract())
                    if md:
                        table_texts.append(md)
            except Exception:
                pass

            body_text = clean_text(page.get_text("text"))
            if body_text:
                blocks.append(
                    ParsedBlock(
                        chapter_path=current_chapter,
                        text=body_text,
                        page_number=page_idx,
                        is_table=False,
                    )
                )
            for md_table in table_texts:
                blocks.append(
                    ParsedBlock(
                        chapter_path=current_chapter,
                        text=md_table,
                        page_number=page_idx,
                        is_table=True,
                    )
                )
    return blocks


def _parse_epub(file_path: Path) -> list[ParsedBlock]:
    book = epub.read_epub(str(file_path))
    blocks: list[ParsedBlock] = []
    for item in book.get_items_of_type(ebooklib.ITEM_DOCUMENT):
        soup = BeautifulSoup(item.get_content(), "html.parser")
        heading = soup.find(["h1", "h2", "h3"])
        chapter = heading.get_text(strip=True) if heading else item.get_name()
        text = clean_text(soup.get_text(separator="\n"))
        if text:
            blocks.append(ParsedBlock(chapter_path=chapter, text=text))
    return blocks


def _parse_markdown(file_path: Path) -> list[ParsedBlock]:
    raw = file_path.read_text(encoding="utf-8", errors="ignore")
    blocks: list[ParsedBlock] = []
    heading_stack: list[tuple[int, str]] = []
    buffer: list[str] = []

    def flush() -> None:
        body = clean_text("\n".join(buffer))
        if body:
            path = " > ".join(title for _, title in heading_stack)
            is_tbl = body.startswith("|") and "\n| ---" in body
            blocks.append(ParsedBlock(chapter_path=path, text=body, is_table=is_tbl))
        buffer.clear()

    for line in raw.splitlines():
        m = re.match(r"^(#{1,4})\s+(.+)$", line)
        if m:
            flush()
            level = len(m.group(1))
            title = m.group(2).strip()
            heading_stack[:] = [(lvl, t) for lvl, t in heading_stack if lvl < level]
            heading_stack.append((level, title))
        else:
            buffer.append(line)
    flush()
    return blocks


def _parse_docx(file_path: Path) -> list[ParsedBlock]:
    document = docx.Document(str(file_path))
    blocks: list[ParsedBlock] = []
    current_chapter = ""
    buffer: list[str] = []

    def flush() -> None:
        body = clean_text("\n".join(buffer))
        if body:
            blocks.append(ParsedBlock(chapter_path=current_chapter, text=body))
        buffer.clear()

    for para in document.paragraphs:
        style_name = para.style.name if para.style else ""
        text = para.text.strip()
        if not text:
            continue
        if style_name.startswith("Heading"):
            flush()
            current_chapter = text
        else:
            buffer.append(text)
    flush()
    return blocks


def _parse_txt(file_path: Path) -> list[ParsedBlock]:
    text = clean_text(file_path.read_text(encoding="utf-8", errors="ignore"))
    return [ParsedBlock(chapter_path="", text=text)] if text else []


def parse_document(file_path: Path) -> list[ParsedBlock]:
    """Parse supported document formats into structural ParsedBlock items."""
    suffix = file_path.suffix.lower()
    if suffix == ".pdf":
        return _parse_pdf(file_path)
    if suffix == ".epub":
        return _parse_epub(file_path)
    if suffix in {".md", ".markdown"}:
        return _parse_markdown(file_path)
    if suffix == ".docx":
        return _parse_docx(file_path)
    if suffix == ".txt":
        return _parse_txt(file_path)
    raise ValueError(f"Unsupported file format: {suffix}")
