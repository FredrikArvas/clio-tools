"""
read_scope.py — läsomfånget per källa, delat mellan analytikern och granskaren.

Problemet (009 v6, 004 v5): revisionen fick andra och ofta kortare utdrag än granskaren.
Analytikern skrev i god tro att ett avsnitt "saknas i utdragen", granskaren hade det framför
sig, och varven tog slut på MÅSTE som bara handlade om läsomfånget.

Här:
- `save_shown` / `load_shown`: vad en roll faktiskt fick se, per källa (teckenintervall i
  texten utan litteraturlista). Analytikern: 02_shown_v<k>.json. Granskaren:
  03_review_texts_v<k>.json.
- `merge_windows`: revisionen får minst granskarens fönster för de källor granskaren pekar
  på i kraven (union, aldrig ersättning).
- `scope_conflicts`: deterministisk flagga före revisionen när föregående rapport säger att
  text ur [n] saknas i utdragen, eller anger hur mycket som lästs, och granskaren har sett
  text ur samma källa.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import passage_selector as ps

REVIEW_FILE = "03_review_texts_v{version}.json"
SHOWN_FILE = "02_shown_v{version}.json"
REVIEWER_REASON = "granskarens utdrag"
MUST = "MÅSTE"

# Formuleringar om läsomfånget i rapporttexten.
SCOPE_RE = re.compile(
    r"(?:saknas|ingår inte|finns inte|visas inte|inte med|inte tillgänglig\w*|har vi inte)"
    r"[^.\n]{0,80}\butdrag"
    r"|\butdrag\w*\b[^.\n]{0,80}\b(?:omfattar|saknar|innehåller inte|täcker inte|tar inte med|"
    r"visar inte|når inte)"
    r"|\b\d[\d \u00a0]*\s+av\s+\d[\d \u00a0]*\s+tecken",
    re.IGNORECASE)
_SENTENCE_RE = re.compile(r"[^.!?\n]+(?:[.!?]+|$)")


def _path(run_dir: Path, pattern: str, version: int) -> Path:
    return Path(run_dir) / pattern.format(version=version)


def save_shown(run_dir: Path, pattern: str, version: int, selections: dict) -> Path:
    """Spara {n: Selection} som läsomfång (intervall, inte texten)."""
    data = {"version": version, "sources": {
        str(n): {"mode": sel.mode, "total": sel.total_chars, "shown": sel.shown_chars,
                 "windows": [[p.start, p.end] for p in sel.passages]}
        for n, sel in sorted(selections.items())}}
    path = _path(run_dir, pattern, version)
    path.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def load_shown(run_dir: Path, pattern: str, version: int) -> dict[int, dict]:
    path = _path(run_dir, pattern, version)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {int(k): v for k, v in (data.get("sources") or {}).items()}


def latest_review(run_dir: Path, version: int) -> dict[int, dict]:
    """Granskarens läsomfång för utkast `version`, annars närmast tidigare granskning."""
    for v in range(version, 0, -1):
        shown = load_shown(run_dir, REVIEW_FILE, v)
        if shown:
            return shown
    return {}


def _merge(spans: list[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
    out: list[list] = []
    for s, e, reason in sorted(spans):
        if out and s <= out[-1][1]:
            out[-1][1] = max(out[-1][1], e)
            if reason not in out[-1][2].split(" + "):
                out[-1][2] += " + " + reason
        else:
            out.append([s, e, reason])
    return [tuple(x) for x in out]


def merge_windows(n: int, text: str, selection: "ps.Selection | None",
                  windows: list) -> "ps.Selection | None":
    """Urvalet för revisionen utökat med granskarens fönster. `text` är källans text
    (litteraturlistan tas bort här, som i passage_selector, så att positionerna stämmer)."""
    text = ps.strip_references(text or "")
    total = len(text)
    if not total or not windows:
        return selection
    if selection is not None and selection.mode == ps.MODE_FULL:
        return selection
    spans = [(p.start, p.end, p.reason) for p in (selection.passages if selection else [])]
    spans += [(max(0, int(s)), min(total, int(e)), REVIEWER_REASON) for s, e in windows
              if int(e) > int(s) and int(s) < total]
    merged = _merge(spans)
    shown = sum(e - s for s, e, _ in merged)
    if shown >= total:
        return ps.Selection(n, ps.MODE_FULL, None, total, total, [ps.Passage(0, total, text, "hela texten")])
    method = selection.method if selection is not None else ps.METHOD_LEXICAL
    return ps.Selection(n, ps.MODE_EXCERPT, method, total, shown,
                        [ps.Passage(s, e, text[s:e], reason) for s, e, reason in merged])


def _refs_in(sentence: str) -> set[int]:
    import report_writer as rw
    return rw._refs(sentence)


def scope_sentences(report: str, reviewer: dict[int, dict]) -> dict[int, list[str]]:
    """Meningar i rapporten som säger att text ur [n] saknas i utdragen eller anger
    läsomfånget, för källor där granskaren har sett text."""
    found: dict[int, list[str]] = {}
    for sentence in _SENTENCE_RE.findall(report or ""):
        if not SCOPE_RE.search(sentence):
            continue
        for n in _refs_in(sentence):
            if n in reviewer and reviewer[n].get("shown"):
                found.setdefault(n, []).append(" ".join(sentence.split())[:220])
    return found


def scope_conflicts(report: str, reviewer: dict[int, dict], shown_now: dict) -> list[str]:
    """MÅSTE-krav för meningarna ur `scope_sentences`. `shown_now` är revisionens urval
    ({n: Selection}), så att kravet anger vad analytikern nu får se."""
    found = scope_sentences(report, reviewer)
    out = []
    for n, sentences in sorted(found.items()):
        rev = reviewer[n]
        sel = shown_now.get(n)
        now = ("hela texten" if sel is not None and sel.mode == ps.MODE_FULL
               else f"{sel.shown_chars} av {sel.total_chars} tecken, däribland alla avsnitt granskaren läste"
               if sel is not None else "ingen text")
        quoted = " | ".join(f"\"{s}\"" for s in sentences[:3])
        out.append(f"{MUST}: [{n}] Rapporten säger att text saknas i utdragen eller anger hur mycket "
                   f"som lästs ({quoted}). Granskaren läste {rev.get('shown')} av {rev.get('total')} "
                   f"tecken ur [{n}]; i denna revision visas {now}. Stryk uppgiften om läsomfånget "
                   f"och pröva påståendet mot texten som nu visas.")
    return out
