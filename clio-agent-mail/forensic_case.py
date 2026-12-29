"""
forensic_case.py — ärendemappar för forensic-flödet.

Varje ärende har ett nummer. Bilagorna sparas i <rot>/<prefix><nummer>/inkommet/,
med en tolkad _OCR.md bredvid varje PDF. Roten sätts med FORENSIC_CASE_ROOT i
.env; utan värde sparas inget och inget ärendenummer krävs.
"""
from __future__ import annotations

import logging
import os
import re
from datetime import date
from pathlib import Path

logger = logging.getLogger("clio-mail.forensic")

INBOX_FOLDER = "inkommet"
# Filnamn som styr Claude Code i en mapp får aldrig komma utifrån
_RESERVED_NAMES = {"claude.md", "claude.local.md", "clio.md"}
_QUOTE_HEADER = re.compile(r"^(>|från:|from:|den .+ skrev|on .+ wrote|-{3,})", re.IGNORECASE)


def case_root() -> Path | None:
    value = os.environ.get("FORENSIC_CASE_ROOT", "").strip()
    return Path(value).expanduser() if value else None


def case_prefix() -> str:
    return os.environ.get("FORENSIC_CASE_PREFIX", "").strip() or "Jessica"


def existing_cases(root: Path) -> set[int]:
    pattern = re.compile(rf"{re.escape(case_prefix())}(\d+)", re.IGNORECASE)
    matches = (pattern.fullmatch(p.name) for p in root.iterdir() if p.is_dir())
    return {int(m.group(1)) for m in matches if m}


def is_expected_case(root: Path, number: int) -> bool:
    """Ett befintligt ärende, eller nästa i ordningen. Annat kan vara en felskrivning."""
    cases = existing_cases(root)
    return number in cases or number == max(cases, default=0) + 1


def case_in_mail(subject: str, body: str) -> int | None:
    """Ärendenumret i ämnet eller i egen text (t.ex. Jessica3). None om otydligt."""
    own_lines = []
    for line in (body or "").splitlines():
        if line.rstrip() == "--" or _QUOTE_HEADER.match(line.strip()):
            break
        own_lines.append(line)
    prefix = re.escape(case_prefix())
    found = {int(n) for n in re.findall(rf"\b{prefix} ?(\d{{1,3}})\b", subject or "", re.IGNORECASE)}
    found |= {int(n) for n in re.findall(rf"\b{prefix}(\d{{1,3}})\b", "\n".join(own_lines), re.IGNORECASE)}
    return found.pop() if len(found) == 1 else None


def case_in_answer(body: str) -> int | None:
    """Numret i svaret på ärendefrågan: första egna raden, t.ex. "3" eller "nytt, Jessica4"."""
    first = next((line.strip() for line in (body or "").splitlines() if line.strip()), "")
    if _QUOTE_HEADER.match(first):
        return None
    pattern = rf"(?:(?:nytt|gammalt)\W+)?(?:{re.escape(case_prefix())} ?)?(\d{{1,3}})\W*"
    match = re.fullmatch(pattern, first, re.IGNORECASE)
    return int(match.group(1)) if match else None


def question_text(root: Path, number: int | None) -> str:
    """Frågan till avsändaren när ärendet inte är givet."""
    cases = sorted(existing_cases(root))
    latest = f"{case_prefix()}{cases[-1]}" if cases else "inget ännu"
    if number is None:
        opening = "Vilket ärende gäller bilagan? Jag har inte sparat eller besvarat något än."
    else:
        opening = (f"{case_prefix()}{number} finns inte, så jag har inte sparat eller besvarat "
                   "något än. Är det ett nytt ärende eller ett gammalt?")
    return (f"{opening}\n\nSenaste ärendet är {latest}.\n"
            "Svara på det här mailet med bara ärendets nummer på första raden.")


def _free_path(folder: Path, name: str, content: bytes) -> Path:
    """Sökväg som inte skriver över något. En identisk fil återanvänds (omförsök)."""
    stem, suffix = Path(name).stem, Path(name).suffix
    path, counter = folder / name, 2
    while path.exists() and path.read_bytes() != content:
        path = folder / f"{stem}_{counter}{suffix}"
        counter += 1
    return path


def _safe_name(name: str) -> str:
    name = Path(name).name
    if name.lower() in _RESERVED_NAMES or name.startswith("."):
        return f"bifogad_{name.lstrip('.')}"
    return name


def _transcript(name: str, text: str, ocr_pages: list[int]) -> str:
    note = f"> Tolkad {date.today().isoformat()}."
    if ocr_pages:
        pages = ", ".join(str(n) for n in ocr_pages)
        note += (f" Sida {pages} är tolkad med tesseract:"
                 " kontrollera tal, datum och namn mot originalet.")
    return f"# OCR: {name}\n\n{note}\n\n{text}\n"


def store(root: Path, number: int, attachments, transcripts: dict) -> list[str]:
    """
    Sparar bilagorna i ärendets mapp och returnerar de sparade filnamnen.
    transcripts: {sökväg till bilaga: (text, OCR-tolkade sidor)} för PDF-filerna.
    """
    if not root.is_dir():
        raise OSError(f"Ärenderoten finns inte: {root}")
    folder = root / f"{case_prefix()}{number}" / INBOX_FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    saved = []
    for meta in attachments:
        content = Path(meta.filepath).read_bytes()
        target = _free_path(folder, _safe_name(meta.filename), content)
        target.write_bytes(content)
        saved.append(target.name)
        if meta.filepath in transcripts:
            text, ocr_pages = transcripts[meta.filepath]
            markdown = _transcript(target.name, text, ocr_pages).encode("utf-8")
            note = _free_path(folder, f"{target.stem}_OCR.md", markdown)
            note.write_bytes(markdown)
            saved.append(note.name)
    return saved


def remove_server_copies(attachments) -> None:
    """Raderar mailtjänstens kopior när filerna finns i ärendemappen."""
    folders = set()
    for meta in attachments:
        path = Path(meta.filepath)
        try:
            path.unlink(missing_ok=True)
            folders.add(path.parent)
        except OSError as error:
            logger.warning(f"[forensic] Kunde inte radera {path}: {error}")
    for folder in folders:
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
