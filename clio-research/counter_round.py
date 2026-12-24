"""
counter_round.py
Motbevisvarvet (B15) på nivå delbar: insamlaren (Sonnet 4.6, WebSearch/WebFetch, inga
filverktyg) letar efter källor som motsäger eller nyanserar utkastets slutsatser, på fler
språk och utanför tidskriftsindexen. Körs en gång, före första granskningen.

Fynden går samma väg som webbfynden i S1 (collector.web_sources): DOI → metadata från
CrossRef i Python, annars webbkälla; fulltextkedjan; nya nummer efter de befintliga.
De läggs till i 01_sources.json med phase_found = "motbevis" och visas för granskaren,
som avgör om de ändrar någon slutsats (MÅSTE → revision, där analytikern ser dem).

Filer: 03_counter_response.txt, 03_counter.json (fynd, avvisade, sökningar), 03_counter.md.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import yaml

sys.path.insert(0, str(Path(__file__).parent))

import collector  # noqa: E402
import source_model as sm  # noqa: E402
from claude_runner import MODEL_COLLECTOR, STATUS_LIMIT, ClaudeResult, run_claude  # noqa: E402
from contact import redact  # noqa: E402

__version__ = "1.0.0"

PROMPTS_S3 = Path(__file__).parent / "config" / "prompts_s3.yaml"
ROLE = "collector"
LEVEL = "delbar"
MAX_FINDS = 15
MAX_TURNS = 60
PHASE = "motbevis"
SUMMARY_SECTIONS = ("kort svar", "luckor")

log = logging.getLogger(__name__)


class CounterError(ValueError):
    pass


@dataclass
class CounterResult:
    status: str                                    # ok | limit | error
    message: str = ""
    added: list[dict] = field(default_factory=list)
    calls: list[tuple[str, ClaudeResult]] = field(default_factory=list)


def load_prompts(path: Path = PROMPTS_S3) -> dict:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def _sections(markdown: str, wanted: tuple[str, ...]) -> str:
    """Texten i de H2-avsnitt vars rubrik börjar med något av `wanted`."""
    out, keep = [], False
    for line in markdown.splitlines():
        m = re.match(r"^##\s+(.*)$", line)
        if m:
            keep = m.group(1).strip().lower().startswith(wanted)
        if keep:
            out.append(line)
    return "\n".join(out).strip()


def build_prompt(protocol: dict, draft_md: str, claims: list, sources: list[dict], filtered: list[dict],
                 prompts: dict) -> tuple[str, str]:
    q = protocol["question"]
    lines = [f"Protokoll: {protocol.get('protocol_id')}", f"Fråga: {q['natural_language']}"]
    if q.get("sub_questions"):
        lines += ["Delfrågor:"] + [f"- {chr(65 + i)}. {s}" for i, s in enumerate(q["sub_questions"])]
    langs = sorted((q.get("keywords_primary") or {}).keys())
    if langs:
        lines.append("Protokollets språk: " + ", ".join(langs))
    claim_lines = [f"- {c.get('id')}: {c.get('claim')} (status {c.get('status')})"
                   for c in claims or [] if isinstance(c, dict)]
    known = [f"- [{s['n']}] {s.get('title')} ({s.get('year') or 'u.å.'})" for s in sources]
    known += [f"- (bortfiltrerad) {s.get('title')} ({s.get('year') or 'u.å.'})" for s in filtered]
    user = "\n\n".join([
        prompts["counter_task"].format(max_finds=MAX_FINDS).strip(),
        "## Protokoll\n\n" + "\n".join(lines),
        "## Rapportens slutsatser\n\n" + (_sections(draft_md, SUMMARY_SECTIONS) or "(avsnitten saknas)"),
        "## Påståenden i registret\n\n" + ("\n".join(claim_lines) or "(inga)"),
        f"## Källor som redan finns ({len(known)})\n\n" + "\n".join(known),
    ])
    return prompts["counter_system"].strip(), user


def parse_reply(text: str) -> tuple[list, list]:
    raw = (text or "").strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", raw, re.DOTALL)
    if fenced:
        raw = fenced.group(1)
    else:
        start, end = raw.find("{"), raw.rfind("}")
        if start == -1 or end <= start:
            raise CounterError("svaret innehåller inget JSON-objekt")
        raw = raw[start:end + 1]
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CounterError(f"svaret är inte giltig JSON: {exc}") from exc
    finds = data.get("motfynd") if isinstance(data, dict) else None
    if not isinstance(finds, list):
        raise CounterError("fältet motfynd saknas eller är inte en lista")
    searches = data.get("sokningar") if isinstance(data.get("sokningar"), list) else []
    return finds, searches


def run(run_dir: Path, protocol: dict, draft_md: str, claims: list, runner: Callable = run_claude,
        fetch_fn=None, crossref_get=None, prompts: dict | None = None,
        current_year: int | None = None) -> CounterResult:
    """Kör motbevisvarvet och lägg till fynden i 01_sources.json. Kastar inte vid modellfel."""
    run_dir = Path(run_dir)
    prompts = prompts or load_prompts()
    sources = sm.read_sources(run_dir)
    try:
        filtered = sm.read_filtered(run_dir)
    except (sm.SourceError, FileNotFoundError):
        filtered = []
    system, user = build_prompt(protocol, draft_md, claims, sources, filtered, prompts)
    result = CounterResult("error")
    prompt = user
    finds = searches = None
    for attempt in (1, 2):
        reply = runner(ROLE, prompt, MODEL_COLLECTOR, run_dir, system_prompt=system, max_turns=MAX_TURNS)
        result.calls.append((f"S3b_counter/{attempt}", reply))
        (run_dir / "03_counter_response.txt").write_text(reply.text or "", encoding="utf-8")
        if reply.status == STATUS_LIMIT:
            result.status, result.message = "limit", f"prenumerationsgräns: {reply.message}"
            return result
        if not reply.is_ok:
            result.message = f"motbevisvarvet: {reply.message}"
            return result
        try:
            finds, searches = parse_reply(reply.text)
            break
        except CounterError as exc:
            log.warning("[B15] svar %d ogiltigt: %s", attempt, exc)
            prompt = user + "\n\n" + prompts["retry_task"].format(problems=f"- {exc}")
    if finds is None:
        result.message = "motbevisvarvets svar var ogiltigt två gånger"
        return result

    new, rejected = collector.web_sources(finds, sources + filtered, LEVEL, crossref_get, current_year)
    taken = {s["n"] for s in sources + filtered if s.get("n")}
    sm.assign_numbers(new, taken)
    for src in new:
        src["phase_found"] = PHASE
    if new:
        if fetch_fn is None:
            import fulltext_fetcher
            fetch_fn = fulltext_fetcher.fetch_fulltexts
        fetch_fn(new, run_dir, LEVEL)
    sm.write_sources(run_dir, sorted(sources + new, key=lambda s: s["n"]))
    payload = {"added": [s["n"] for s in new], "finds": finds, "rejected": rejected, "searches": searches}
    (run_dir / "03_counter.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                                             encoding="utf-8")
    (run_dir / "03_counter.md").write_text(render_markdown(new, rejected, searches), encoding="utf-8")
    result.status, result.added = "ok", new
    numbers = ", ".join("[%d]" % s["n"] for s in new) or "inga"
    result.message = (f"{len(finds)} fynd, {len(new)} nya källor ({numbers}), "
                      f"{len(rejected)} avvisade, {len(searches)} sökningar")
    return result


def render_markdown(new: list[dict], rejected: list[dict], searches: list) -> str:
    lines = ["# Motbevisvarvet (B15)", "", f"Nya källor: {len(new)}. Avvisade fynd: {len(rejected)}. "
             f"Sökningar: {len(searches)}.", "", "## Nya källor", ""]
    for s in new:
        lines.append(f"- [{s['n']}] {s.get('title')} ({s.get('year') or 'u.å.'}). Läsnivå: {s['read_level']}. "
                     f"{s['relevance']['why']}")
    if not new:
        lines.append("Inga.")
    lines += ["", "## Sökningar", "", "| Sökning | Språk | Var | Resultat |", "|---|---|---|---|"]
    for q in searches:
        if isinstance(q, dict):
            lines.append("| " + " | ".join(" ".join(str(q.get(k) or "").split()).replace("|", "/")
                                             for k in ("query", "language", "where", "result")) + " |")
    if rejected:
        lines += ["", "## Avvisade fynd", ""]
        for r in rejected:
            find = r["find"] if isinstance(r["find"], dict) else {"title": str(r["find"])}
            lines.append(f"- {find.get('title') or find.get('url')}: {r['reason']}.")
    return redact("\n".join(lines) + "\n")
