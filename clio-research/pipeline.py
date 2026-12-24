"""
pipeline.py — flödet i clio-research v2 (PLAN_research_pipeline_v2.md avsnitt 4).

  S1_collect    collector.collect            → 01_sources.json/.md, 01_filtered.json, kallor/
  S2_analyse    report_writer.analyse/revise → 02_draft_v<k>.md, 02_claims_v<k>.json
                + report_lint (report_writer.check) → 03_lint_v<k>.json
                MÅSTE-fel → revision, högst max_revisions varv (2), därefter needs_human
  S3a_refcheck  PLATS FÖR ref_checker.py (inte byggd)
  S3b_review    PLATS FÖR granskaren i ny session och motbevisvarvet på nivå delbar (inte byggda)
  S4_deliver    PLATS FÖR leveransen: Word, mail, Qdrant (inte byggd)
  → ready_for_human

Varje steg är en funktion som tar en RunContext och returnerar None (gå vidare till
state.current_step) eller tillståndet när körningen stoppar (pausad, klar, behöver människa).
Ett nytt steg läggs till i STEP_HANDLERS utan att loopen i run_pipeline ändras.

Prenumerationsgräns (ClaudeResult.status == "limit") → paused_limit. Alla modellanrop går via
claude_runner. Slutkoder: 0 ready_for_human, 2 protokollfel, 3 paused_limit, 4 needs_human.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import run_state as rs
from contact import redact
from run_control import log_line

EXIT_OK, EXIT_PROTOCOL, EXIT_PAUSED, EXIT_HUMAN = 0, 2, 3, 4


@dataclass
class Steps:
    """Funktionerna flödet anropar. Byts ut i testerna."""
    runner: Callable
    collect: Callable
    analyse: Callable
    revise: Callable
    check: Callable


def default_steps() -> Steps:
    import collector
    import report_writer
    from claude_runner import run_claude
    return Steps(runner=run_claude, collect=collector.collect, analyse=report_writer.analyse,
                 revise=report_writer.revise, check=report_writer.check)


@dataclass
class RunContext:
    """Det ett steg behöver: tillstånd, körkatalog, protokoll och stegfunktionerna."""
    state: rs.RunState
    run_dir: Path
    protocol: dict
    steps: Steps

    @property
    def level(self) -> str:
        return self.protocol.get("niva", "standard")

    @property
    def max_rounds(self) -> int:
        return min(int(self.protocol.get("max_revisions", rs.MAX_REVISION_ROUNDS)), rs.MAX_REVISION_ROUNDS)

    def log(self, line: str) -> None:
        log_line(self.run_dir, line)

    def save(self) -> None:
        rs.save_state(self.state, self.run_dir)

    def record(self, label: str, result) -> None:
        if result is not None:
            rs.record_usage(self.state, self.run_dir, label, result.model or "?",
                            result.usage or {}, result.cost_usd or 0.0)

    def stop(self, status: str, note: str) -> rs.RunState:
        if status == "paused_limit":
            rs.mark_paused(self.state, redact(note))
        else:
            rs.set_status(self.state, status, note=redact(note))
        self.log(f"{self.state.current_step}: {status} – {note}")
        self.save()
        return self.state

    def advance(self, next_step: str) -> None:
        self.state.current_step = next_step
        self.save()


def _lint_file(run_dir: Path, version: int) -> Path:
    return run_dir / f"03_lint_v{version}.json"


# ── Stegen ────────────────────────────────────────────────────────────────────

def step_collect(ctx: RunContext) -> rs.RunState | None:
    rs.set_status(ctx.state, "collecting", "S1_collect")
    ctx.save()
    ctx.log(f"S1_collect start (nivå {ctx.level})")
    res = ctx.steps.collect(ctx.run_dir, ctx.protocol, runner=ctx.steps.runner)
    for label, call in res.calls:
        ctx.record(label, call)
    if res.status == "limit":
        return ctx.stop("paused_limit", res.message)
    if not res.is_ok:
        return ctx.stop("needs_human", f"insamlingen misslyckades: {res.message}")
    ctx.log(f"S1_collect klar: {res.message}")
    if not res.counts.get("sources"):
        return ctx.stop("needs_human", "inga källor i underlaget efter insamlingen")
    ctx.advance("S2_analyse")
    return None


def _write_draft(ctx: RunContext, revising: bool):
    """Första utkastet eller en revision enligt senaste kravlistan."""
    state = ctx.state
    if revising:
        lint_data = json.loads(_lint_file(ctx.run_dir, state.draft_version).read_text(encoding="utf-8"))
        ctx.log(f"S2 revision {state.revision_round} av utkast v{state.draft_version} "
                f"({len(lint_data['requirements'])} krav)")
        return ctx.steps.revise(ctx.run_dir, ctx.protocol, lint_data["requirements"],
                                previous=state.draft_version, runner=ctx.steps.runner)
    ctx.log("S2 första utkast")
    return ctx.steps.analyse(ctx.run_dir, ctx.protocol, runner=ctx.steps.runner, version=1)


def step_analyse(ctx: RunContext) -> rs.RunState | None:
    state = ctx.state
    revising = state.draft_version > 0
    rs.set_status(state, "revising" if revising else "analysing", "S2_analyse")
    ctx.save()
    draft = _write_draft(ctx, revising)
    ctx.record(f"S2_analyse/v{draft.version}", draft.result)
    result = draft.result
    if result is not None and result.status == "limit":
        return ctx.stop("paused_limit", f"prenumerationsgräns i S2: {result.message}")
    if result is not None and result.status == "error":
        return ctx.stop("needs_human", f"analysanropet misslyckades: {result.message}")

    lint = ctx.steps.check(ctx.run_dir, ctx.protocol, draft)
    payload = {"version": draft.version, "status": lint.status, "must": len(lint.must),
               "should": len(lint.should), "requirements": lint.requirements()}
    _lint_file(ctx.run_dir, draft.version).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    state.draft_version = draft.version
    ctx.log(f"rapportkontroll v{draft.version}: {lint.status}, MÅSTE {len(lint.must)}, BÖR {len(lint.should)}")
    if lint.status == "PASS":
        ctx.advance("S3a_refcheck")
    elif state.revision_round < ctx.max_rounds:
        state.revision_round += 1
        ctx.save()
    else:
        return ctx.stop("needs_human",
                        f"MÅSTE-fel kvar i utkast v{draft.version} efter {state.revision_round} revisionsvarv")
    return None


def step_refcheck(ctx: RunContext) -> rs.RunState | None:
    # PLATS FÖR ref_checker.py: [n] ↔ litteraturlista ↔ 01_sources.json, DOI mot CrossRef,
    # URL 200/3xx (403 noteras). MÅSTE-fel ska leda tillbaka till S2 som en revision.
    rs.set_status(ctx.state, "reviewing", "S3a_refcheck")
    ctx.log("S3a_refcheck: ref_checker.py inte byggd – steget hoppas över")
    ctx.advance("S3b_review")
    return None


def step_review(ctx: RunContext) -> rs.RunState | None:
    # PLATS FÖR granskaren (Opus, ny session, roll reviewer) på standard och delbar,
    # och motbevisvarvet (B15) på delbar. REVISE → S2, FAIL → needs_human.
    note = "ingen granskning på nivå snabb" if ctx.level == "snabb" else "granskaren inte byggd – steget hoppas över"
    ctx.log(f"S3b_review: {note}")
    ctx.advance("S4_deliver")
    return None


def step_deliver(ctx: RunContext) -> rs.RunState | None:
    # PLATS FÖR leveransen: final.md, Word (report_writer.build_word), Dropbox, mail och Qdrant.
    final = rs.draft_path(ctx.run_dir, ctx.state.draft_version)
    if final.exists():
        (ctx.run_dir / "final.md").write_text(final.read_text(encoding="utf-8"), encoding="utf-8")
    ctx.log("S4_deliver: leverans inte byggd – final.md kopierad, ingen Word, mail eller Qdrant")
    return ctx.stop("ready_for_human",
                    f"utkast v{ctx.state.draft_version} godkänt av rapportkontrollen; "
                    f"granskning och leverans återstår")


STEP_HANDLERS: dict[str, Callable[[RunContext], rs.RunState | None]] = {
    "S1_collect": step_collect,
    "S2_analyse": step_analyse,
    "S3a_refcheck": step_refcheck,
    "S3b_review": step_review,
    "S4_deliver": step_deliver,
}


def run_pipeline(state: rs.RunState, run_dir: Path, protocol: dict, steps: Steps | None = None) -> rs.RunState:
    """Kör från state.current_step tills körningen är klar, pausad eller behöver en människa."""
    ctx = RunContext(state, run_dir, protocol, steps or default_steps())
    while True:
        handler = STEP_HANDLERS.get(state.current_step)
        if handler is None:
            return ctx.stop("needs_human", f"okänt steg {state.current_step!r}")
        stopped = handler(ctx)
        if stopped is not None:
            return stopped


def exit_code(state: rs.RunState) -> int:
    return {"ready_for_human": EXIT_OK, "delivered": EXIT_OK, "paused_limit": EXIT_PAUSED}.get(state.status, EXIT_HUMAN)
