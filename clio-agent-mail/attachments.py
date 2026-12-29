"""
attachments.py — textextraktion ur e-postbilagor

Stödda format:
  Text:     .txt, .md, .csv
  PDF:      .pdf  (pdfplumber)
  Word:     .docx (python-docx)
  Excel:    .xlsx, .xls (openpyxl)
  PowerPoint: .pptx (python-pptx)
  Bilder:   .png, .gif, .jpg, .jpeg (Claude vision via base64)

Bilder returneras som base64-strängar i ett separat fält —
de skickas till Claude som image-innehållsblock, inte som text.
"""
import base64
import csv
import io
import logging
import re
import subprocess
import zipfile
from xml.etree import ElementTree
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

TEXT_LIMIT = 8000   # max tecken per bilaga att injicera i prompten


@dataclass
class AttachmentResult:
    filename: str
    filepath: str
    mime_type: str
    text: Optional[str] = None          # extraherad text (None om ej läsbar)
    image_b64: Optional[str] = None     # base64-bild för vision (PNG/JPG/GIF)
    image_media_type: Optional[str] = None
    error: Optional[str] = None
    warning: Optional[str] = None      # läst, men inte allt
    ocr_pages: list[int] = field(default_factory=list)   # PDF-sidor tolkade med OCR


def extract(filepath: str | Path, limit: int | None = TEXT_LIMIT,
            ocr: bool = False) -> AttachmentResult:
    """
    Extraherar text eller bilddata ur en bilaga.
    Returnerar AttachmentResult med text eller image_b64 ifyllt.
    limit: max antal tecken text, None = hela texten.
    ocr: tolka inskannade PDF-sidor med tesseract (tar några sekunder per sida).
    """
    path = Path(filepath)
    suffix = path.suffix.lower()
    result = AttachmentResult(
        filename=path.name,
        filepath=str(path),
        mime_type=_mime(suffix),
    )

    try:
        if suffix in (".txt", ".md"):
            result.text = _read_text(path)
        elif suffix == ".csv":
            result.text = _read_csv(path)
        elif suffix == ".pdf":
            result.text, result.warning, result.ocr_pages = _read_pdf(path, ocr=ocr)
        elif suffix == ".docx":
            result.text = _read_docx(path)
        elif suffix in (".xlsx", ".xls"):
            result.text = _read_excel(path)
        elif suffix == ".pptx":
            result.text = _read_pptx(path)
        elif suffix in (".png", ".jpg", ".jpeg", ".gif"):
            result.image_b64, result.image_media_type = _read_image(path, suffix)
        else:
            result.error = f"Format inte stödt: {suffix}"
        if result.text is not None:
            result.text = result.text[:limit]
    except ImportError as e:
        result.error = f"Saknar paket: {e} — kör: pip install {_missing_pkg(suffix)}"
        logger.warning(f"[bilagor] {result.error}")
    except Exception as e:
        result.error = str(e)
        logger.error(f"[bilagor] Fel vid läsning av {path.name}: {e}")

    return result


# ── Textextraktorer ───────────────────────────────────────────────────────────

def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _read_csv(path: Path) -> str:
    text = path.read_text(encoding="utf-8", errors="replace")
    reader = csv.reader(io.StringIO(text))
    rows = ["\t".join(row) for row in reader]
    return "\n".join(rows)


# Färre tecken än så på en sida med bild tolkas som en inskannad sida
_SCANNED_PAGE_CHARS = 30
# psm 1 rättar upp vridna sidor innan tolkningen
_TESSERACT = ["tesseract", "stdin", "stdout", "-l", "swe+eng", "--psm", "1"]
OCR_DPI = 300
OCR_MAX_PAGES = 150          # per fil; längre tid än så stoppar postflödet för länge
OCR_PAGE_TIMEOUT = 120       # sekunder


def _ocr_page(path: Path, number: int) -> str:
    """Tolkar en sida (1-baserat nummer) med tesseract. Inget skrivs till disk."""
    import pymupdf
    with pymupdf.open(str(path)) as document:
        picture = document[number - 1].get_pixmap(dpi=OCR_DPI).tobytes("png")
    done = subprocess.run(
        _TESSERACT, input=picture, capture_output=True, check=True, timeout=OCR_PAGE_TIMEOUT,
    )
    return done.stdout.decode("utf-8", errors="replace").strip()


def _try_ocr_page(path: Path, number: int) -> str:
    try:
        return _ocr_page(path, number)
    except (subprocess.SubprocessError, OSError, ImportError, RuntimeError) as error:
        logger.warning(f"[bilagor] OCR misslyckades på sida {number} i {path.name}: {error}")
        return ""


def _page_list(numbers: list[int]) -> str:
    return ", ".join(str(n) for n in numbers)


def _read_pdf(path: Path, ocr: bool = False) -> tuple[str, Optional[str], list[int]]:
    """
    Returnerar (text, varning, OCR-tolkade sidor). Varningen anger sidor som inte
    gick att läsa. Med ocr=True tolkas inskannade sidor och texten sidmärks.
    """
    import pdfplumber
    pages, unread, interpreted = [], [], []
    with pdfplumber.open(str(path)) as pdf:
        total = len(pdf.pages)
        for number, page in enumerate(pdf.pages, 1):
            text = (page.extract_text() or "").strip()
            is_scanned = not text or (len(text) < _SCANNED_PAGE_CHARS and page.images)
            if is_scanned and ocr and len(interpreted) < OCR_MAX_PAGES:
                found = _try_ocr_page(path, number)
                # Några enstaka tecken är skräp: sidan ska då redovisas som oläst
                if len(found) >= max(_SCANNED_PAGE_CHARS, len(text)):
                    text, is_scanned = found, False
                    interpreted.append(number)
            if is_scanned:
                unread.append(number)
            if text:
                pages.append(f"[Sida {number}]\n{text}" if ocr else text)
    warning = None
    if unread:
        warning = (f"sida {_page_list(unread)} av {total} har ingen läsbar text "
                   "(inskannad eller tom)")
    return "\n\n".join(pages), warning, interpreted


_WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_WORD_PARTS = re.compile(r"word/(document|header\d*|footer\d*|footnotes|endnotes)\.xml")


def _word_lines(element) -> list[str]:
    """Textrader ur ett Word-element: ett stycke per rad, en tabellrad per rad."""
    if element.tag == f"{_WORD}p":
        pieces = []
        for node in element.iter():
            if node.tag == f"{_WORD}t":
                pieces.append(node.text or "")
            elif node.tag in (f"{_WORD}tab", f"{_WORD}br"):
                pieces.append(" ")
        line = "".join(pieces).strip()
        return [line] if line else []
    if element.tag == f"{_WORD}tr":
        cells = [" ".join(_word_lines_in(cell)) for cell in element.findall(f"{_WORD}tc")]
        return [" | ".join(cells)] if any(cells) else []
    return _word_lines_in(element)


def _word_lines_in(element) -> list[str]:
    return [line for child in element for line in _word_lines(child)]


def _read_docx(path: Path) -> str:
    """Brödtext och tabeller först, därefter sidhuvud, sidfot och noter."""
    with zipfile.ZipFile(path) as archive:
        names = [n for n in archive.namelist() if _WORD_PARTS.fullmatch(n)]
        names.sort(key=lambda n: (n != "word/document.xml", n))
        lines = []
        for name in names:
            lines += _word_lines(ElementTree.fromstring(archive.read(name)))
    return "\n".join(lines)


def _read_excel(path: Path) -> str:
    from openpyxl import load_workbook
    wb = load_workbook(str(path), read_only=True, data_only=True)
    parts = []
    for sheet in wb.sheetnames:
        ws = wb[sheet]
        parts.append(f"[{sheet}]")
        for row in ws.iter_rows(values_only=True):
            cells = [str(c) if c is not None else "" for c in row]
            if any(c for c in cells):
                parts.append("\t".join(cells))
    return "\n".join(parts)


def _read_pptx(path: Path) -> str:
    from pptx import Presentation
    prs = Presentation(str(path))
    slides = []
    for i, slide in enumerate(prs.slides, 1):
        texts = []
        for shape in slide.shapes:
            if shape.has_text_frame:
                texts.append(shape.text_frame.text)
        if texts:
            slides.append(f"[Bild {i}]\n" + "\n".join(texts))
    return "\n\n".join(slides)


def _read_image(path: Path, suffix: str):
    data = path.read_bytes()
    b64 = base64.standard_b64encode(data).decode()
    media_map = {
        ".png":  "image/png",
        ".jpg":  "image/jpeg",
        ".jpeg": "image/jpeg",
        ".gif":  "image/gif",
    }
    return b64, media_map.get(suffix, "image/png")


# ── Hjälpfunktioner ───────────────────────────────────────────────────────────

def _mime(suffix: str) -> str:
    return {
        ".pdf":  "application/pdf",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ".png":  "image/png",
        ".jpg":  "image/jpeg",
        ".jpeg": "image/jpeg",
        ".gif":  "image/gif",
        ".csv":  "text/csv",
        ".txt":  "text/plain",
        ".md":   "text/markdown",
    }.get(suffix, "application/octet-stream")


def _missing_pkg(suffix: str) -> str:
    return {
        ".pdf":  "pdfplumber",
        ".docx": "python-docx",
        ".xlsx": "openpyxl",
        ".xls":  "openpyxl",
        ".pptx": "python-pptx",
    }.get(suffix, "okänt paket")
