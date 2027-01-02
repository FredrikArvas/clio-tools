"""
reviewer.py
S3b i research-pipeline v2: granskaren (Opus 5.5) i en NY session (`claude -p` med
--no-session-persistence, annan systemprompt, roll reviewer: bara WebFetch, inga filverktyg).

Granskaren ser (PLAN avsnitt 4.2 och 11):
    - protokollet (med protokollets egna granskningskriterier)
    - utkastet och påståenderegistret
    - rapportkontrollens kvarvarande BÖR och referenskontrollen (S3a)
    - bortfiltrerade källor, steg 1: titel och skäl (B11)
    - källtexterna för de citerade källorna och motbevisvarvets nya källor: hela texten när
      den ryms, annars utdrag valda per påstående (påståendet och citatet är frågorna, så
      att avsnittet med citatet kommer med)
aldrig analytikerns resonemang.

Från den andra granskningen är kraven låsta (review_lock.py): granskaren får sina förra
MÅSTE och vad som ändrats, och MÅSTE som gäller något annat degraderas till BÖR.

B11 steg 2: granskaren kan be om hela texten för högst fem bortfiltrerade källor
("read_filtered"); då görs ett andra anrop med texterna innan verdiktet.

Verdikt: PASS (inga MÅSTE), REVISE (MÅSTE finns), FAIL (→ needs_human). Ett PASS med MÅSTE
behandlas som REVISE. Ogiltigt svar → ett nytt försök, sedan status error.

Filer: 03_review_v<k>.md (läsbar), 03_review_v<k>.json, 03_review_response_v<k>_<n>.txt.
Omgranskas samma utkast sparas den tidigare som 03_review_v<k>_fore<n>.json/.md.

CLIO_RESEARCH_REVIEW_MODEL byter granskarens modell (standard MODEL_REVIEWER).
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import yaml

sys.path.insert(0, str(Path(__file__).parent))

import passage_selector as ps  # noqa: E402
import read_scope as rsc  # noqa: E402
import report_lint as rl  # noqa: E402
import report_writer as rw  # noqa: E402
import review_lock as lock  # noqa: E402
import source_model as sm  # noqa: E402
from claude_runner import MODEL_REVIEWER, STATUS_LIMIT, ClaudeResult, run_claude  # noqa: E402
from contact import redact  # noqa: E402

__version__ = "1.0.0"

PROMPTS_S3 = Path(__file__).parent / "config" / "prompts_s3.yaml"
ROLE = "reviewer"
MODEL_ENV = "CLIO_RESEARCH_REVIEW_MODEL"
MAX_TURNS = 30
VERDICTS = ("PASS", "REVISE", "FAIL")
LEVELS = (rl.MUST, rl.SHOULD)
MAX_READ_FILTERED = 5
FILTERED_TEXT_CHARS = 120_000
# Granskaren får källtexterna för de citerade källorna. 900k tecken (≈ 360k tokens) plus
# utkast, register och kontroller ryms väl i Opus 5.5:s 1M tokens.
REVIEW_TEXT_BUDGET = int(os.environ.get("CLIO_RESEARCH_REVIEW_TEXT_CHARS", 400_000))  # 900k gav ~480k tokens per granskning

log = logging.getLogger(__name__)


class ReviewFormatError(ValueError):
    pass


@dataclass
class Review:
    version: int
    status: str                                   # ok | limit | error
    verdict: str | None = None
    summary: str = ""
    requirements: list[dict] = field(default_factory=list)
    claims_checked: list[dict] = field(default_factory=list)
    include_sources: list[int] = field(default_factory=list)
    read_filtered: list[int] = field(default_factory=list)
    message: str = ""
    locked_to: int | None = None                  # utkastet vars granskning kraven är låsta mot
    degraded: int = 0                             # MÅSTE som blev BÖR enligt låsningen
    calls: list[tuple[str, ClaudeResult]] = field(default_factory=list)

    @property
    def must(self) -> list[dict]:
        return [r for r in self.requirements if r["level"] == rl.MUST]

    @property
    def should(self) -> list[dict]:
        return [r for r in self.requirements if r["level"] == rl.SHOULD]

    def requirement_lines(self) -> list[str]:
        return [f"{r['level']} [granskning p{r.get('point') or '?'}] {r.get('place') or '-'}: {r['text']}"
                for r in self.must + self.should]

    def to_dict(self) -> dict:
        return {"version": self.version, "verdict": self.verdict, "summary": self.summary,
                "must": len(self.must), "should": len(self.should), "requirements": self.requirements,
                "claims_checked": self.claims_checked, "include_sources": self.include_sources,
                "read_filtered": self.read_filtered, "locked_to": self.locked_to,
                "degraded": self.degraded}

    def to_markdown(self) -> str:
        lines = [f"# Granskning, utkast {self.version}", "",
                 f"Verdikt: **{self.verdict}**. MÅSTE: {len(self.must)}. BÖR: {len(self.should)}.", "",
                 "## Sammanfattning", "", self.summary or "(ingen)", ""]
        if self.locked_to is not None:
            lines += [f"Låsta krav mot granskningen av utkast {self.locked_to}: {self.degraded} MÅSTE "
                      "nedgraderade till BÖR.", ""]
        for title, items in (("MÅSTE", self.must), ("BÖR", self.should)):
            lines += [f"## {title}", ""]
            if not items:
                lines += ["Inga.", ""]
                continue
            lines += ["| Punkt | Plats | Krav |", "|---|---|---|"]
            lines += [f"| {r.get('point') or '-'} | {rl._cell(str(r.get('place') or '-'))} | {rl._cell(r['text'])} |"
                      for r in items]
            lines.append("")
        if self.claims_checked:
            lines += ["## Påståenden prövade mot källtexten", "", "| Id | Resultat | Kommentar |", "|---|---|---|"]
            lines += [f"| {rl._cell(str(c.get('id')))} | {rl._cell(str(c.get('result')))} | "
                      f"{rl._cell(str(c.get('note') or ''))} |" for c in self.claims_checked]
            lines.append("")
        if self.read_filtered:
            lines += [f"Bortfiltrerade källor lästa i fulltext: {', '.join(map(str, self.read_filtered))}.", ""]
        if self.include_sources:
            lines += [f"Tas in i underlaget (urvalsfel): {', '.join(map(str, self.include_sources))}.", ""]
        return redact("\n".join(lines))


def load_prompts(path: Path = PROMPTS_S3) -> dict:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


# ── Svaret ────────────────────────────────────────────────────────────────────

def parse_review(text: str) -> dict:
    """Granskarens JSON → normaliserat objekt. Kastar ReviewFormatError vid fel format."""
    raw = (text or "").strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", raw, re.DOTALL)
    if fenced:
        raw = fenced.group(1)
    else:
        start, end = raw.find("{"), raw.rfind("}")
        if start == -1 or end <= start:
            raise ReviewFormatError("svaret innehåller inget JSON-objekt")
        raw = raw[start:end + 1]
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ReviewFormatError(f"svaret är inte giltig JSON: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise ReviewFormatError("svaret ska vara ett JSON-objekt")
    verdict = str(data.get("verdict") or "").strip().upper()
    if verdict not in VERDICTS:
        raise ReviewFormatError(f"verdict måste vara PASS, REVISE eller FAIL, fick {data.get('verdict')!r}")
    reqs = []
    for i, r in enumerate(data.get("requirements") or []):
        if not isinstance(r, dict) or not str(r.get("text") or "").strip():
            raise ReviewFormatError(f"krav {i + 1} saknar text")
        level = str(r.get("level") or "").strip().upper().replace("MASTE", "MÅSTE").replace("BOR", "BÖR")
        if level not in LEVELS:
            raise ReviewFormatError(f"krav {i + 1}: level måste vara MÅSTE eller BÖR")
        req = {"level": level, "point": r.get("point"), "place": r.get("place"),
               "text": " ".join(str(r["text"]).split())}
        req.update({k: r[k] for k in ("previous", "quote") if r.get(k) not in (None, "", "null")})
        reqs.append(req)
    if verdict == "PASS" and any(r["level"] == rl.MUST for r in reqs):
        verdict = "REVISE"                       # MÅSTE går före verdiktet
    if verdict == "REVISE" and not any(r["level"] == rl.MUST for r in reqs):
        raise ReviewFormatError("REVISE kräver minst ett MÅSTE-krav")
    ints = lambda v: [n for n in (v or []) if isinstance(n, int)]  # noqa: E731
    return {"verdict": verdict, "summary": " ".join(str(data.get("summary") or "").split()),
            "requirements": reqs,
            "claims_checked": [c for c in data.get("claims_checked") or [] if isinstance(c, dict)],
            "read_filtered": ints(data.get("read_filtered"))[:MAX_READ_FILTERED],
            "include_sources": ints(data.get("include_sources"))}


# ── Underlaget ────────────────────────────────────────────────────────────────

def _view_lines(protocol: dict) -> list[str]:
    q = protocol.get("question") or {}
    lines = [f"Protokoll: {protocol.get('protocol_id')}", f"Titel: {protocol.get('title') or '-'}",
             f"Fråga: {q.get('natural_language')}"]
    if q.get("sub_questions"):
        lines += ["Delfrågor:"] + [f"- {chr(65 + i)}. {s}" for i, s in enumerate(q["sub_questions"])]
    lines.append(f"Hypotes: {protocol.get('hypothesis') or 'ingen uttalad hypotes'}")
    if protocol.get("scope"):
        lines.append(f"Avgränsning: {protocol['scope']}")
    context = rw.protocol_view(protocol).get("context")
    if context:          # samma bakgrund som analytikern fick (t.ex. "Vad är redan känt")
        lines += ["Bakgrund:", context]
    return lines


def claim_queries(claims: list, n: int) -> list[str]:
    """Frågorna för urvalet ur källa n: varje påstående som citerar den, med citatet."""
    out = []
    for c in claims or []:
        if isinstance(c, dict) and n in (c.get("sources") or []):
            out.append(" ".join(x for x in (str(c.get("claim") or ""), str(c.get("quote") or "")) if x))
    return out


def select_review_texts(run_dir: Path, sources: list[dict], numbers: list[int], claims: list,
                        question: str, budget: int = REVIEW_TEXT_BUDGET,
                        embed_fn="default") -> dict[int, ps.Selection]:
    """Hela texten eller påståendenära utdrag för källorna `numbers`."""
    if embed_fn == "default":
        embed_fn = ps.default_embed()
    by_n = {s["n"]: s for s in sources}
    texts = {n: ps.read_body(run_dir, by_n[n]) for n in numbers if n in by_n}
    texts = {n: t for n, t in texts.items() if t}
    demands = {n: len(ps.strip_references(t)) for n, t in texts.items()}
    weights = {n: 1.0 + len(claim_queries(claims, n)) for n in texts}
    alloc = ps.allocate(demands, weights, budget)
    out = {}
    for n, text in texts.items():
        queries = [question] + claim_queries(claims, n)
        vectors = None
        if embed_fn is not None and demands[n] > alloc[n]:
            try:
                vectors = embed_fn(queries)
            except Exception as exc:
                log.warning("[S3b] inbäddning misslyckades, lexikal reserv: %s", exc)
        out[n] = ps.select_passages(n, text, queries, alloc[n], embed_fn if vectors else None, vectors)
    return out


def analyst_scope_line(scope: dict | None) -> str | None:
    """Vad analytikern såg av källan när utkastet skrevs (02_shown_v<k>.json)."""
    if not scope:
        return None
    if scope.get("mode") == ps.MODE_FULL:
        return "Analytikern såg: hela texten."
    windows = ", ".join(f"{s}–{e}" for s, e in (scope.get("windows") or [])[:40])
    return (f"Analytikern såg: {scope.get('shown')} av {scope.get('total')} tecken (tecken {windows}). "
            "Bygger ett krav på ett avsnitt utanför dessa, ange teckenpositionen; revisionen får "
            "då se samma avsnitt.")


def source_text_section(sources: list[dict], numbers: list[int], selections: dict, new_numbers: set[int],
                        analyst_scope: dict | None = None) -> str:
    by_n = {s["n"]: s for s in sources}
    analyst_scope = analyst_scope or {}
    blocks = []
    for n in numbers:
        src = by_n.get(n)
        if src is None:
            continue
        head = (f"### [{n}] {src.get('title')} ({src.get('year') or 'u.å.'}). Läsnivå: {src.get('read_level')}."
                + (" NY ur motbevisvarvet – fanns inte när utkastet skrevs." if n in new_numbers else ""))
        parts = [head]
        if analyst_scope and selections.get(n) is not None:
            line = analyst_scope_line(analyst_scope.get(n)) if n in analyst_scope else \
                "Analytikern såg: ingen text ur källan (bara metadata och sammanfattning)."
            parts.append(line)
        if src.get("abstract"):
            parts += ["Sammanfattning:", src["abstract"].strip()]
        sel = selections.get(n)
        if sel is not None:
            parts.append(ps.render_text_block(sel))
        else:
            parts.append("Ingen sparad fulltext; bara metadata och sammanfattning.")
        blocks.append("\n".join(parts))
    return "\n\n".join(blocks) or "(inga)"


def filtered_section(filtered: list[dict]) -> str:
    if not filtered:
        return "Inga källor är bortfiltrerade."
    lines = ["| Nr | Titel | År | Steg | Skäl | Likhet | Text sparad |", "|---|---|---|---|---|---|---|"]
    for s in filtered:
        f = s.get("filtered") or {}
        sim = (s.get("relevance") or {}).get("similarity")
        lines.append("| " + " | ".join(rl._cell(str(x)) for x in (
            s.get("n") or "utan nr", s.get("title"), s.get("year") or "", f.get("stage") or "",
            f.get("reason") or "", "" if sim is None else f"{sim:.2f}", "ja" if s.get("text_path") else "nej")) + " |")
    return "\n".join(lines)


def without_appendices(draft_md: str) -> str:
    """Bilagorna (register, söklogg, oanvända källor) skrivs av koden och skickas redan
    separat; utkastet till granskaren utelämnar dem för att spara tokens."""
    return re.sub(r"(?ms)^## Bilagor[ \t]*$.*?(?=^## |^---[ \t]*$|\Z)", "", draft_md).strip()


def build_prompt(protocol: dict, level: str, draft_md: str, claims: list, lint_should: list[str],
                 refcheck_md: str, filtered: list[dict], source_texts: str, round_no: int, max_rounds: int,
                 counter_md: str | None, prompts: dict,
                 baseline: "lock.Baseline | None" = None) -> tuple[str, str]:
    criteria = protocol.get("review_criteria") or []
    extra = ("Protokollets egna granskningskriterier:\n" + "\n".join(f"- {c}" for c in criteria)) if criteria else ""
    task = prompts["review_task"].format(level=level, round=round_no, max_rounds=max_rounds,
                                         extra_criteria=extra).strip()
    parts = [
        task,
        "## Protokoll\n\n" + "\n".join(_view_lines(protocol)),
        "## Utkastet\n\n<<<UTKAST\n" + without_appendices(draft_md) + "\nUTKAST>>>",
        "## Påståenderegistret\n\n```json\n" + json.dumps(claims or [], ensure_ascii=False, indent=1) + "\n```",
        "## Rapportkontroll (deterministisk) – kvarvarande BÖR\n\n" + ("\n".join(f"- {s}" for s in lint_should) or "Inga."),
        "## Referenskontroll (S3a, deterministisk)\n\n" + (refcheck_md.strip() or "Inte körd."),
    ]
    if counter_md:
        parts.append("## Motbevisvarvet (B15)\n\n" + counter_md.strip())
    parts += ["## Bortfiltrerade källor (steg 1)\n\n" + filtered_section(filtered),
              "## Källtexter för citerade källor\n\n" + source_texts]
    if baseline is not None:
        parts.append(lock.prompt_section(baseline, prompts["review_lock"]))
    return prompts["reviewer_system"].strip(), "\n\n".join(parts)


# ── Huvudfunktion ─────────────────────────────────────────────────────────────

def review(run_dir: Path, protocol: dict, version: int, round_no: int, max_rounds: int,
           runner: Callable = run_claude, prompts: dict | None = None, embed_fn="default") -> Review:
    """Granska utkast `version`. Kastar inte vid modellfel: status limit eller error."""
    run_dir = Path(run_dir)
    prompts = prompts or load_prompts()
    level = protocol.get("niva") or "standard"
    draft_md = (run_dir / f"02_draft_v{version}.md").read_text(encoding="utf-8")
    claims_data = json.loads((run_dir / f"02_claims_v{version}.json").read_text(encoding="utf-8"))
    claims = claims_data.get("claims") or []
    sources = sm.read_sources(run_dir)
    try:
        filtered = sm.read_filtered(run_dir)
    except (sm.SourceError, FileNotFoundError):
        filtered = []
    lint_path = run_dir / f"03_lint_v{version}.json"
    lint_should = []
    if lint_path.exists():
        lint_should = [r for r in json.loads(lint_path.read_text(encoding="utf-8")).get("requirements", [])
                       if r.startswith(rl.SHOULD)]
    ref_path = run_dir / f"03_refcheck_v{version}.md"
    refcheck_md = ref_path.read_text(encoding="utf-8") if ref_path.exists() else ""
    counter_path = run_dir / "03_counter.md"
    counter_md = counter_path.read_text(encoding="utf-8") if counter_path.exists() else None
    new_numbers = {s["n"] for s in sources if s.get("phase_found") == "motbevis"}

    cited = rl.cited_numbers(draft_md)
    numbers = sorted(set(cited) | new_numbers)
    question = (protocol.get("question") or {}).get("natural_language") or ""
    selections = select_review_texts(run_dir, sources, numbers, claims, question, embed_fn=embed_fn)
    rsc.save_shown(run_dir, rsc.REVIEW_FILE, version, selections)
    analyst_scope = rsc.load_shown(run_dir, rsc.SHOWN_FILE, version)
    baseline = lock.load_baseline(run_dir, version)
    system, user = build_prompt(protocol, level, draft_md, claims, lint_should, refcheck_md, filtered,
                                source_text_section(sources, numbers, selections, new_numbers, analyst_scope),
                                round_no, max(round_no, max_rounds), counter_md, prompts, baseline)

    out = Review(version, "error")
    parsed = _ask(run_dir, version, 1, system, user, prompts, runner, out)
    if parsed is None:
        return out
    if parsed["read_filtered"]:
        out.read_filtered = parsed["read_filtered"]
        extra = _filtered_texts(run_dir, filtered, parsed["read_filtered"])
        second = user + "\n\n## Ditt första svar\n\n```json\n" + json.dumps(parsed, ensure_ascii=False) + \
            "\n```\n\n## Hela texter för bortfiltrerade källor (steg 2)\n\n" + extra + "\n\n" + \
            prompts["review_second_pass"].strip()
        parsed = _ask(run_dir, version, 2, system, second, prompts, runner, out)
        if parsed is None:
            return out
    out.status = "ok"
    out.verdict, out.summary = parsed["verdict"], parsed["summary"]
    out.requirements, out.claims_checked = parsed["requirements"], parsed["claims_checked"]
    if baseline is not None:
        out.locked_to = baseline.version
        out.requirements, out.degraded = lock.enforce(out.requirements, baseline)
        if out.verdict == "REVISE" and not out.must:
            out.verdict = "PASS"
    known_filtered = {s.get("n") for s in filtered if s.get("n")}
    out.include_sources = [n for n in parsed["include_sources"] if n in known_filtered]
    lock.archive(run_dir, version)
    (run_dir / f"03_review_v{version}.md").write_text(out.to_markdown(), encoding="utf-8")
    (run_dir / f"03_review_v{version}.json").write_text(json.dumps(out.to_dict(), ensure_ascii=False, indent=2)
                                                        + "\n", encoding="utf-8")
    return out


def _ask(run_dir: Path, version: int, step: int, system: str, user: str, prompts: dict, runner: Callable,
         out: Review) -> dict | None:
    prompt = user
    model = os.environ.get(MODEL_ENV, "").strip() or MODEL_REVIEWER
    for attempt in (1, 2):
        reply = runner(ROLE, prompt, model, run_dir, system_prompt=system, max_turns=MAX_TURNS)
        out.calls.append((f"S3b_review/v{version}.{step}.{attempt}", reply))
        (run_dir / f"03_review_response_v{version}_{step}_{attempt}.txt").write_text(reply.text or "",
                                                                                     encoding="utf-8")
        if reply.status == STATUS_LIMIT:
            out.status, out.message = "limit", f"prenumerationsgräns i granskningen: {reply.message}"
            return None
        if not reply.is_ok:
            out.status, out.message = "error", f"granskningsanropet misslyckades: {reply.message}"
            return None
        try:
            return parse_review(reply.text)
        except ReviewFormatError as exc:
            log.warning("[S3b] granskningssvar ogiltigt (%s): %s", attempt, exc)
            prompt = user + "\n\n" + prompts["retry_task"].format(problems=f"- {exc}")
    out.status, out.message = "error", "granskarens svar var ogiltigt två gånger"
    return None


def _filtered_texts(run_dir: Path, filtered: list[dict], numbers: list[int]) -> str:
    by_n = {s.get("n"): s for s in filtered if s.get("n")}
    blocks = []
    for n in numbers:
        src = by_n.get(n)
        if src is None:
            blocks.append(f"### [{n}]\nFinns inte bland de bortfiltrerade källorna.")
            continue
        text = ps.strip_references(ps.read_body(run_dir, src))
        head = f"### [{n}] {src.get('title')} ({src.get('year') or 'u.å.'})"
        if not text:
            body = "Ingen sparad fulltext. Sammanfattning: " + (src.get("abstract") or "saknas")
        elif len(text) <= FILTERED_TEXT_CHARS:
            body = f"HELA TEXTEN ({len(text)} tecken):\n<<<TEXT\n{text}\nTEXT>>>"
        else:
            body = (f"UTDRAG: de första {FILTERED_TEXT_CHARS} av {len(text)} tecken.\n<<<TEXT\n"
                    f"{text[:FILTERED_TEXT_CHARS]}\nTEXT>>>")
        blocks.append(head + "\n" + body)
    return "\n\n".join(blocks)


def include_filtered(run_dir: Path, numbers: list[int], reason: str) -> list[int]:
    """B11: flytta bortfiltrerade källor som granskaren tagit in till 01_sources.json."""
    if not numbers:
        return []
    sources = sm.read_sources(run_dir)
    filtered = sm.read_filtered(run_dir)
    moved = []
    keep = []
    for s in filtered:
        if s.get("n") in numbers:
            s = dict(s)
            s.pop("filtered", None)
            rel = dict(s.get("relevance") or {})
            if rel.get("role") in (None, sm.ROLE_MISMATCH):
                rel["role"] = "direkt"
            rel["why"] = f"Intagen av granskaren (urvalsfel): {reason}"[:400]
            s["relevance"] = rel
            moved.append(s)
        else:
            keep.append(s)
    if moved:
        sm.write_sources(run_dir, sorted(sources + moved, key=lambda s: s["n"]))
        sm.write_filtered(run_dir, keep)
    return [s["n"] for s in moved]
