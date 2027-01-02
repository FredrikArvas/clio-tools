"""
delivery.py
S4 i research-pipeline v2: leveransen efter godkänd granskning.

    1. final.md  (det godkända utkastet). Källförteckning och bilagor delas ut till
       final_bilagor.md/.docx; hela utkastet sparas då som final_full.md
    2. final.docx via `node clio-docx/md2docx.js <in> <out> --profile <profil>`: $CLIO_DOCX_PROFILE,
       annars protokollets Profil, annars aiab; misslyckas profilen görs ett försök med aiab.
       Nivå snabb och `word: false` ger ingen Word.
    3. kopia till save_to/v2_<datum>/ (save_to som slutar på v2_… används som den är) (Dropbox på servern, /mnt/wde2/Dropbox/...):
       rapporten (.md, .docx), granskningen, referenskontrollen och källunderlaget
    4. Qdrant-indexering (vigil_research); saknas Qdrant loggas det och leveransen fortsätter
    (statusmailet skickas av pipeline.py efter leveransen, med Word bifogad)

save_to bestäms i ordning: protokollets output.save_to (JSON-protokoll eller
`main.py --save-to`), sedan `save_to:` i protokollets kodblock "Styrfält (output)", sedan Markdown-raden i protokollets OUTPUTPATHS omräknad till
serverns Dropbox (CLIO_DROPBOX_ROOT, standard /mnt/wde2/Dropbox) om mappen finns.
Ingen save_to → filerna finns bara i körkatalogen (loggas).

Varje delsteg fångar sina fel: ett fel i Word, kopiering eller Qdrant skrivs i
resultatet men stoppar inte leveransen av final.md.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).parent))

import report_writer as rw  # noqa: E402
import source_model as sm  # noqa: E402

__version__ = "1.0.0"

DEFAULT_PROFILE = "aiab"
DROPBOX_ROOT_DEFAULT = "/mnt/wde2/Dropbox"
_CONTROL_RE = re.compile(r"Styrfält \(output\):?\s*```[^\n]*\n(.*?)```", re.DOTALL)
_OUTPUTPATH_RE = re.compile(r"Rapport \(Markdown\):\s*(\S.*?\.md)\s*$", re.MULTILINE)
_APPENDIX_SECTIONS = ("källförteckning", "bilagor")
_FOOTER_RE = re.compile(r"\n---[ \t]*\n\s*©.*\Z", re.DOTALL)

log = logging.getLogger(__name__)


@dataclass
class DeliveryResult:
    final_md: Path
    docx: Path | None = None
    copied_to: Path | None = None
    copied: list[str] = field(default_factory=list)
    indexed: bool = False
    profile: str | None = None
    problems: list[str] = field(default_factory=list)

    def summary(self) -> str:
        parts = [f"final.md{' + final.docx' if self.docx else ''}"]
        parts.append(f"kopierad till {self.copied_to}" if self.copied_to else "ingen kopia (save_to saknas)")
        parts.append("Qdrant indexerad" if self.indexed else "Qdrant inte indexerad")
        if self.problems:
            parts.append("problem: " + "; ".join(self.problems))
        return ", ".join(parts)


def docx_profile(protocol: dict | None = None) -> str:
    """$CLIO_DOCX_PROFILE, annars protokollets Profil (METADATA), annars aiab."""
    return (os.environ.get("CLIO_DOCX_PROFILE") or ((protocol or {}).get("output") or {}).get("profile")
            or DEFAULT_PROFILE)


def control_fields(run_dir: Path) -> dict:
    """Styrfälten i protokollets kodblock "Styrfält (output)" (mall v2, spår C): word, save_to."""
    md = Path(run_dir) / "protocol.md"
    if not md.exists():
        return {}
    text = md.read_text(encoding="utf-8", errors="replace")
    m = _CONTROL_RE.search(text)
    if not m:
        return {}
    fields = {}
    for line in m.group(1).splitlines():
        key, sep, value = line.partition(":")
        if sep and key.strip() in ("word", "save_to"):
            fields[key.strip()] = value.strip()
    if "word" in fields:
        fields["word"] = fields["word"].lower() not in ("false", "nej", "no", "0")
    return fields


def resolve_save_to(run_dir: Path, protocol: dict) -> Path | None:
    output = protocol.get("output") or {}
    if output.get("save_to"):
        return Path(output["save_to"])
    control = control_fields(run_dir)
    if control.get("save_to") and Path(control["save_to"]).is_absolute():
        return Path(control["save_to"])
    md = Path(run_dir) / "protocol.md"
    if md.exists():
        m = _OUTPUTPATH_RE.search(md.read_text(encoding="utf-8", errors="replace"))
        if m and m.group(1).startswith("Dropbox/"):
            root = Path(os.environ.get("CLIO_DROPBOX_ROOT", DROPBOX_ROOT_DEFAULT))
            folder = (root / m.group(1)[len("Dropbox/"):]).parent
            if folder.is_dir():
                return folder
            log.info("[S4] OUTPUTPATHS pekar på %s som inte finns; ingen kopia", folder)
    return None


def target_dir(save_to: Path, today: str) -> Path:
    """D4: ny rapport i save_to/v2_<datum>/ (gamla filer lämnas orörda)."""
    return save_to if save_to.name.startswith("v2_") else save_to / f"v2_{today}"


def split_report(markdown: str, appendix_name: str) -> tuple[str, str] | None:
    """(huvudrapport, bilagefil). None när rapporten saknar källförteckning och bilagor.
    Titel, metarad och sidfot står i båda; huvudrapporten hänvisar till bilagefilen."""
    footer_match = _FOOTER_RE.search(markdown)
    footer = footer_match.group(0).strip() if footer_match else ""
    text = markdown[:footer_match.start()] if footer_match else markdown
    head, *sections = re.split(r"(?m)^(?=## )", text)
    main, appendix = [], []
    for section in sections:
        title = section.splitlines()[0][3:].strip().casefold()
        (appendix if title in _APPENDIX_SECTIONS else main).append(section.rstrip())
    if not appendix:
        return None
    note = ("## Källor och bilagor\n\nSiffrorna inom hakparentes hänvisar till källförteckningen. Den finns, "
            f"tillsammans med eventuella bilagor, i filen {appendix_name}.")
    appendix_head = re.sub(r"(?m)^(# .+?)\s*$", r"\1 – källor och bilagor", head.rstrip(), count=1)

    def join(parts):
        return "\n\n".join(p for p in parts if p) + "\n"

    return join([head.rstrip(), *main, note, footer]), join([appendix_head, *appendix, footer])


def deliver(run_dir: Path, protocol: dict, version: int, run_id: str, word_fn: Callable | None = None,
            index_fn: Callable | None = None, today: str | None = None) -> DeliveryResult:
    run_dir = Path(run_dir)
    today = today or date.today().isoformat()
    level = protocol.get("niva") or "standard"
    draft = run_dir / f"02_draft_v{version}.md"
    final = run_dir / "final.md"
    final.write_text(draft.read_text(encoding="utf-8"), encoding="utf-8")
    result = DeliveryResult(final_md=final)

    word_fn = word_fn or (lambda md, lvl, profile, created: rw.build_word(md, lvl, profile=profile, created=created))
    profile = docx_profile(protocol)
    stem = protocol.get("protocol_id") or "rapport"
    full_text = final.read_text(encoding="utf-8")
    full, appendix = final, None
    parts = split_report(full_text, f"{stem}_bilagor")
    if parts:
        full, appendix = run_dir / "final_full.md", run_dir / "final_bilagor.md"
        full.write_text(full_text, encoding="utf-8")
        final.write_text(parts[0], encoding="utf-8")
        appendix.write_text(parts[1], encoding="utf-8")
    appendix_docx = None
    if control_fields(run_dir).get("word") is False or (protocol.get("output") or {}).get("word") is False:
        log.info("[S4] word: false i protokollet – ingen Word")
    else:
        result.docx = _word(word_fn, final, level, profile, today, result)
        if appendix and result.docx:
            appendix_docx = _word(word_fn, appendix, level, result.profile, today, result)
            result.profile = result.profile or profile

    save_to = resolve_save_to(run_dir, protocol)
    if save_to is not None:
        try:
            _copy(run_dir, version, target_dir(save_to, today), protocol, result,
                  appendix=appendix, appendix_docx=appendix_docx)
        except OSError as exc:
            result.problems.append(f"kopiering till {save_to}: {exc}")
            log.warning("[S4] kopieringen misslyckades: %s", exc)

    try:
        if index_fn is None:
            import qdrant_indexer
            index_fn = qdrant_indexer.index_report
        index_fn(protocol, sm.read_sources(run_dir), full, run_id)
        result.indexed = _qdrant_reachable() if index_fn.__module__ == "qdrant_indexer" else True
    except Exception as exc:                            # Qdrant saknas: logga och fortsätt
        result.problems.append(f"Qdrant: {exc}")
        log.warning("[S4] Qdrant-indexeringen misslyckades: %s", exc)

    (run_dir / "04_delivery.json").write_text(json.dumps({
        "final_md": str(final), "docx": str(result.docx) if result.docx else None,
        "copied_to": str(result.copied_to) if result.copied_to else None, "copied": result.copied,
        "indexed": result.indexed, "problems": result.problems, "profile": result.profile},
        ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def _word(word_fn: Callable, final: Path, level: str, profile: str, today: str,
          result: DeliveryResult) -> Path | None:
    """Word med protokollets profil; misslyckas en annan profil än aiab (t.ex. research innan
    spår B:s clio-docx finns på servern) görs ett nytt försök med aiab."""
    for prof in dict.fromkeys((profile, DEFAULT_PROFILE)):
        try:
            out = word_fn(final, level, prof, today)
            result.profile = prof
            return out
        except Exception as exc:                        # WordError, saknad node m.m.
            result.problems.append(f"Word ({prof}): {exc}")
            log.warning("[S4] Word med profil %s misslyckades: %s", prof, exc)
    return None


def _qdrant_reachable() -> bool:
    try:
        import qdrant_indexer
        client, _ = qdrant_indexer._connect()
        return client is not None
    except Exception:
        return False


def _copy(run_dir: Path, version: int, target: Path, protocol: dict, result: DeliveryResult,
          appendix: Path | None, appendix_docx: Path | None) -> None:
    target.mkdir(parents=True, exist_ok=True)
    stem = protocol.get("protocol_id") or "rapport"
    files = [(run_dir / "final.md", f"{stem}.md"), (run_dir / "final.docx", f"{stem}.docx"),
             (appendix, f"{stem}_bilagor.md"), (appendix_docx, f"{stem}_bilagor.docx"),
             (run_dir / f"03_review_v{version}.md", f"{stem}_granskning.md"),
             (run_dir / f"03_refcheck_v{version}.md", f"{stem}_referenskontroll.md"),
             (run_dir / "03_counter.md", f"{stem}_motbevisvarv.md"),
             (run_dir / "01_sources.md", f"{stem}_kallunderlag.md"),
             (run_dir / f"02_claims_v{version}.json", f"{stem}_pastaenden.json")]
    for src, name in files:
        if src and src.exists():
            shutil.copyfile(src, target / name)
            result.copied.append(name)
    result.copied_to = target
