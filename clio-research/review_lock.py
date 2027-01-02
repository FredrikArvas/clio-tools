"""
review_lock.py — låsta krav i granskningsvarven (S3b), så att loopen konvergerar.

Från den andra granskningen av en körning får ett MÅSTE bara
    a) gälla ett MÅSTE ur förra granskningen som inte åtgärdats ("previous": "K<n>"), eller
    b) gälla text som ändrats sedan det utkast förra granskningen såg ("quote": ordagrant
       ur utkastet eller påståenderegistret).
Alla andra MÅSTE blir BÖR. Regeln står i granskarprompten och tvingas igenom här.

"Förra granskningen" är den senaste 03_review_v<k>.json med k ≤ aktuell version som inte
är FAIL. Vid en omgranskning av samma utkast (--resume --force) är inget ändrat, så bara
de egna kraven kan stå kvar som MÅSTE.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

MUST, SHOULD = "MÅSTE", "BÖR"
MIN_QUOTE_CHARS = 12
MIN_WORD_OVERLAP = 0.2
DIFF_CHARS = 60_000
DEGRADED_NOTE = "[nedgraderat från MÅSTE: nytt fynd i oförändrad text]"
_REVIEW_NAME = re.compile(r"^03_review_v(\d+)\.json$")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[\"'“”(\[]?[A-ZÅÄÖÉ\[])")
_ANCHOR_RE = re.compile(r"\bP\d+\b|\[\d+\]")
_ELLIPSIS_RE = re.compile(r"\[?(?:…|\.\.\.)\]?")
_CLAIM_FIELDS = ("claim", "quote", "status", "read_level", "sources", "subquestion")


@dataclass
class Baseline:
    """Förra granskningen och vad som ändrats sedan dess."""
    version: int
    requirements: dict[str, dict] = field(default_factory=dict)      # K<n> → MÅSTE-krav
    added: list[str] = field(default_factory=list)                   # nya/ändrade textenheter
    removed: list[str] = field(default_factory=list)
    text: str = ""                                                   # utkastet, normaliserat
    changed_spans: list[tuple[int, int]] = field(default_factory=list)
    changed_claims: list[dict] = field(default_factory=list)


def normalize(text: str) -> str:
    text = re.sub(r"[*_`]+", "", str(text or ""))
    text = re.sub(r"[“”„«»]", '"', text).replace("’", "'").replace("‘", "'")
    return " ".join(text.split()).casefold()


def units(markdown: str) -> list[str]:
    """Utkastet delat i meningar; tabellrader och rubriker hålls hela."""
    out = []
    for line in (markdown or "").splitlines():
        s = line.strip()
        if not s or re.fullmatch(r"[-*_|:\s]+", s):
            continue
        if s.startswith(("|", "#")):
            out.append(s)
        else:
            out += [p for p in _SENTENCE_SPLIT.split(s) if p.strip()]
    return out


def _key(unit: str) -> str:
    return re.sub(r"^(?:[-+>]|\d+\.)\s+", "", normalize(unit))


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _claims(run_dir: Path, version: int) -> list[dict]:
    return [c for c in _read_json(run_dir / f"02_claims_v{version}.json").get("claims") or []
            if isinstance(c, dict)]


def previous_review(run_dir: Path, version: int) -> tuple[int, dict] | None:
    found = []
    for path in Path(run_dir).glob("03_review_v*.json"):
        m = _REVIEW_NAME.match(path.name)
        if m and int(m.group(1)) <= version:
            found.append((int(m.group(1)), path))
    for k, path in sorted(found, reverse=True):
        data = _read_json(path)
        if data.get("verdict") in ("PASS", "REVISE"):
            return k, data
    return None


def load_baseline(run_dir: Path, version: int) -> Baseline | None:
    """None vid den första granskningen (eller om förra utkastet inte går att läsa)."""
    run_dir = Path(run_dir)
    prev = previous_review(run_dir, version)
    if prev is None:
        return None
    k, data = prev
    try:
        old = (run_dir / f"02_draft_v{k}.md").read_text(encoding="utf-8")
        new = (run_dir / f"02_draft_v{version}.md").read_text(encoding="utf-8")
    except OSError:
        return None
    base = Baseline(k)
    musts = [r for r in data.get("requirements") or [] if r.get("level") == MUST]
    base.requirements = {f"K{i}": r for i, r in enumerate(musts, start=1)}

    old_keys = {_key(u) for u in units(old)}
    new_units = units(new)
    new_keys = {_key(u) for u in new_units}
    base.removed = [u for u in units(old) if _key(u) not in new_keys]
    parts, pos = [], 0
    for unit in new_units:
        key = _key(unit)
        if key not in old_keys:
            base.added.append(unit)
            base.changed_spans.append((pos, pos + len(key)))
        parts.append(key)
        pos += len(key) + 1
    base.text = " ".join(parts)

    old_claims = [[c.get(f) for f in _CLAIM_FIELDS] for c in _claims(run_dir, k)]
    base.changed_claims = [c for c in _claims(run_dir, version)
                           if [c.get(f) for f in _CLAIM_FIELDS] not in old_claims]
    return base


def quote_is_changed(quote: str, base: Baseline) -> bool:
    """Finns citatet i text som ändrats sedan förra granskningen?"""
    fragments = [normalize(f).strip(" \"'.") for f in _ELLIPSIS_RE.split(str(quote or ""))]
    needle = max(fragments, key=len, default="")
    if len(needle) < MIN_QUOTE_CHARS:
        return False
    start = base.text.find(needle)
    while start != -1:
        end = start + len(needle)
        if any(start < e and s < end for s, e in base.changed_spans):
            return True
        start = base.text.find(needle, start + 1)
    return any(needle in normalize(c.get("claim")) or needle in normalize(c.get("quote"))
               for c in base.changed_claims)


def _words(req: dict) -> set[str]:
    return set(re.findall(r"\w{5,}", normalize(f"{req.get('place') or ''} {req.get('text') or ''}")))


def same_requirement(new: dict, old: dict) -> bool:
    """Skydd mot att ett nytt fynd hängs på ett gammalt nummer: kraven ska dela påstående-id
    eller källnummer, eller en rimlig andel ord."""
    anchors = [set(_ANCHOR_RE.findall(f"{r.get('place') or ''} {r.get('text') or ''}")) for r in (new, old)]
    if anchors[0] & anchors[1]:
        return True
    a, b = _words(new), _words(old)
    return bool(a and b) and len(a & b) / len(a | b) >= MIN_WORD_OVERLAP


def _previous_id(value) -> str:
    m = re.search(r"\d+", str(value or ""))
    return f"K{m.group(0)}" if m else ""


def enforce(requirements: list[dict], base: Baseline) -> tuple[list[dict], int]:
    """Degradera MÅSTE som bryter regeln. Returnerar (kraven, antal nedgraderade)."""
    out, degraded = [], 0
    for r in requirements:
        if r.get("level") == MUST:
            old = base.requirements.get(_previous_id(r.get("previous")))
            if not ((old is not None and same_requirement(r, old)) or quote_is_changed(r.get("quote"), base)):
                r = dict(r, level=SHOULD, degraded=True, text=f"{DEGRADED_NOTE} {r['text']}")
                degraded += 1
        out.append(r)
    return out, degraded


def _clip(items: list[str], limit: int) -> str:
    lines, used = [], 0
    for i, item in enumerate(items):
        used += len(item)
        if used > limit:
            lines.append(f"(… {len(items) - i} till utelämnade)")
            break
        lines.append(f"- {item}")
    return "\n".join(lines) or "Inget."


def prompt_section(base: Baseline, instruction: str) -> str:
    """Det granskaren får se från varv 2: regeln, egna MÅSTE och vad som ändrats."""
    reqs = "\n".join(f"- {kid} [punkt {r.get('point') or '?'}] {r.get('place') or '-'}: {r.get('text')}"
                     for kid, r in base.requirements.items()) or "Inga."
    claims = [json.dumps(c, ensure_ascii=False) for c in base.changed_claims]
    return "\n\n".join([
        "## Låsta krav\n\n" + instruction.format(previous_version=base.version).strip(),
        f"### Dina MÅSTE-krav på utkast {base.version}\n\n{reqs}",
        "### Ny eller ändrad text i utkastet\n\n" + _clip(base.added, DIFF_CHARS),
        "### Text som tagits bort\n\n" + _clip(base.removed, DIFF_CHARS // 3),
        "### Nya eller ändrade rader i påståenderegistret\n\n" + _clip(claims, DIFF_CHARS // 3),
    ])


def archive(run_dir: Path, version: int) -> None:
    """Omgranskning av samma utkast: spara den tidigare granskningen före överskrivningen."""
    run_dir = Path(run_dir)
    if not (run_dir / f"03_review_v{version}.json").exists():
        return
    n = 1
    while (run_dir / f"03_review_v{version}_fore{n}.json").exists():
        n += 1
    for suffix in ("json", "md"):
        path = run_dir / f"03_review_v{version}.{suffix}"
        if path.exists():
            path.replace(run_dir / f"03_review_v{version}_fore{n}.{suffix}")
