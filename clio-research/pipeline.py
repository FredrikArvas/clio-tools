"""
pipeline.py — flödet i clio-research v2 (PLAN_research_pipeline_v2.md avsnitt 4, 10–12).

  S1_collect    collector.collect            → 01_sources.json/.md, 01_filtered.json, kallor/
  S2_analyse    report_writer.analyse/revise → 02_draft_v<k>.md, 02_claims_v<k>.json
                + report_lint (report_writer.check) → 03_lint_v<k>.json
                MÅSTE-fel → revision, högst max_revisions varv, därefter needs_human
  S3a_refcheck  ref_checker.check            → 03_refcheck_v<k>.md/.json
                MÅSTE → revision (räknas som granskningsvarv)
  S3b_review    standard/delbar: reviewer.review (Opus, ny session) → 03_review_v<k>.md/.json
                delbar: motbevisvarvet (counter_round, B15) en gång före första granskningen
                PASS → S4; REVISE → S2 med kravlistan 03_requirements_v<k>.json
                (högst 1 varv på standard, 2 på delbar); FAIL → needs_human
                snabb: ingen granskning
  S4_deliver    delivery.deliver: final.md, final.docx, kopia till save_to, Qdrant
  → ready_for_human (statusmail med Word bifogad)

Statusmail (B12) vid start, ready_for_human och needs_human/paused_limit, via notify.

Varje steg är en funktion som tar en RunContext och returnerar None (gå vidare till
state.current_step) eller tillståndet när körningen stoppar (pausad, klar, behöver människa).

Prenumerationsgräns (status "limit") → paused_limit; kontofel (inloggning, kredit) → paused_auth. Alla modellanrop går via claude_runner.
Slutkoder: 0 ready_for_human, 2 protokollfel, 3 paused_limit/paused_auth, 4 needs_human.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import run_state as rs
from claude_runner import AUTH_PREFIX
from contact import redact
from run_control import _mark_method, log_line

EXIT_OK, EXIT_PROTOCOL, EXIT_PAUSED, EXIT_HUMAN = 0, 2, 3, 4
REVIEW_ROUNDS_BY_LEVEL = {"snabb": 0, "standard": 1, "delbar": 2}


@dataclass
class Steps:
    """Funktionerna flödet anropar. Byts ut i testerna. None = steget hoppas över
    (refcheck, review, counter, deliver) respektive inga mail (notify)."""
    runner: Callable
    collect: Callable
    analyse: Callable
    revise: Callable
    check: Callable
    refcheck: Callable | None = None
    review: Callable | None = None
    counter: Callable | None = None
    deliver: Callable | None = None
    notify: Callable | None = None


def default_steps() -> Steps:
    import collector
    import counter_round
    import delivery
    import notify
    import ref_checker
    import report_writer
    import reviewer
    from claude_runner import run_claude
    return Steps(runner=run_claude, collect=collector.collect, analyse=report_writer.analyse,
                 revise=report_writer.revise, check=report_writer.check, refcheck=ref_checker.check,
                 review=reviewer.review, counter=counter_round.run, deliver=delivery.deliver,
                 notify=notify.send_status)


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

    @property
    def max_review_rounds(self) -> int:
        """Revisioner efter S3: snabb 2 (bara referenskontrollen), standard 1, delbar 2."""
        if self.level == "snabb":
            return self.max_rounds
        return min(self.max_rounds, REVIEW_ROUNDS_BY_LEVEL.get(self.level, 1))

    @property
    def question(self) -> str:
        return ((self.protocol.get("question") or {}).get("natural_language") or "")[:80]

    def log(self, line: str) -> None:
        log_line(self.run_dir, line)

    def save(self) -> None:
        rs.save_state(self.state, self.run_dir)

    def record(self, label: str, result) -> None:
        if result is not None:
            rs.record_usage(self.state, self.run_dir, label, result.model or "?",
                            result.usage or {}, result.cost_usd or 0.0)

    def notify(self, subject: str, body: str, attachments: list | None = None) -> None:
        if self.steps.notify is None:
            return
        try:
            sent = self.steps.notify(subject, body, attachments)
            self.log(f"statusmail {'skickat' if sent else 'inte skickat'}: {subject}")
        except Exception as exc:                        # mail får aldrig stoppa körningen
            self.log(f"statusmail misslyckades: {exc}")

    def stop(self, status: str, note: str) -> rs.RunState:
        if status == "paused_limit" and AUTH_PREFIX in note:
            status = "paused_auth"
        if status in rs.PAUSED:
            rs.mark_paused(self.state, redact(note), status)
        else:
            rs.set_status(self.state, status, note=redact(note))
        self.log(f"{self.state.current_step}: {status} – {note}")
        self.save()
        if status in ("needs_human",) + rs.PAUSED:
            action = ("\n\nÅtgärd: logga in på nytt på servern (claude, /login) eller fyll på krediten; "
                      "att vänta hjälper inte." if status == "paused_auth" else "")
            self.notify(f"{status}: {self.state.run_id}",
                        f"Körningen {self.state.run_id} har stannat med status {status} i steg "
                        f"{self.state.current_step}.\n\nFråga: {self.question}\n\nSkäl: {note}{action}\n\n"
                        f"Körkatalog: {self.run_dir}\nÅteruppta: python3 clio-research/main.py --resume "
                        f"{self.state.run_id}" + (" --force" if status == "needs_human" else "") + "\n")
        return self.state

    def advance(self, next_step: str) -> None:
        self.state.current_step = next_step
        self.save()


def _lint_file(run_dir: Path, version: int) -> Path:
    return run_dir / f"03_lint_v{version}.json"


def _requirements_file(run_dir: Path, version: int) -> Path:
    return run_dir / f"03_requirements_v{version}.json"


def _load_claims(run_dir: Path, version: int) -> list:
    path = run_dir / f"02_claims_v{version}.json"
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8")).get("claims") or []


# ── Stegen ────────────────────────────────────────────────────────────────────

def step_collect(ctx: RunContext) -> rs.RunState | None:
    first = not any(h.get("status") == "collecting" for h in ctx.state.history)
    rs.set_status(ctx.state, "collecting", "S1_collect")
    ctx.save()
    ctx.log(f"S1_collect start (nivå {ctx.level})")
    if first:
        ctx.notify(f"start: {ctx.state.run_id}",
                   f"Körningen {ctx.state.run_id} har startat på nivå {ctx.level}.\n\nFråga: {ctx.question}\n\n"
                   f"Körkatalog: {ctx.run_dir}\n")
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
    """Första utkastet eller en revision enligt senaste kravlistan (granskning/referenskontroll
    om den finns för utkastet, annars rapportkontrollen)."""
    state = ctx.state
    if revising:
        req_file = _requirements_file(ctx.run_dir, state.draft_version)
        source = req_file if req_file.exists() else _lint_file(ctx.run_dir, state.draft_version)
        requirements = json.loads(source.read_text(encoding="utf-8"))["requirements"]
        ctx.log(f"S2 revision av utkast v{state.draft_version} enligt {source.name} ({len(requirements)} krav)")
        return ctx.steps.revise(ctx.run_dir, ctx.protocol, requirements,
                                previous=state.draft_version, runner=ctx.steps.runner)
    ctx.log("S2 första utkast")
    return ctx.steps.analyse(ctx.run_dir, ctx.protocol, runner=ctx.steps.runner, version=1)


def _mark_manual_base(draft, manual_version: int) -> None:
    """Revisionen skriver om Metod; behåll uppgiften att en människa reviderat underlaget."""
    line = (f"- Manuell revision: version {manual_version} är reviderad av en människa; "
            f"version {draft.version} är en automatisk revision av den.")
    draft.markdown = _mark_method(draft.markdown, line)
    draft.md_path.write_text(draft.markdown, encoding="utf-8")


def step_analyse(ctx: RunContext) -> rs.RunState | None:
    state = ctx.state
    revising = state.draft_version > 0
    rs.set_status(state, "revising" if revising else "analysing", "S2_analyse")
    ctx.save()
    draft = _write_draft(ctx, revising)
    if revising and state.manual_draft and draft.version > state.manual_draft and draft.ok:
        _mark_manual_base(draft, state.manual_draft)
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


def _send_back(ctx: RunContext, requirements: list[str], why: str) -> rs.RunState | None:
    """Tillbaka till S2 med en kravlista ur S3, eller needs_human när varven är slut.
    Ett manuellt reviderat utkast revideras aldrig automatiskt. Efter --resume --force
    (state.forced) medges ett revisionsvarv utöver båda begränsningarna."""
    state = ctx.state
    version = state.draft_version
    if state.manual_draft == version and not state.forced:
        _requirements_file(ctx.run_dir, version).write_text(json.dumps(
            {"version": version, "from": why, "manual": True, "requirements": requirements},
            ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return ctx.stop("needs_human", f"{why} i det manuellt reviderade utkastet v{version} "
                                       f"({len(requirements)} krav); ingen automatisk revision")
    if state.review_round >= ctx.max_review_rounds and not state.forced:
        return ctx.stop("needs_human", f"{why} i utkast v{version} efter {state.review_round} granskningsvarv")
    _requirements_file(ctx.run_dir, version).write_text(json.dumps(
        {"version": version, "from": why, "requirements": requirements}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    forced = " med --force" if state.forced else ""
    state.forced = False                           # gäller ett varv
    state.review_round += 1
    state.revision_round = 0                       # rapportkontrollens varv räknas per granskningsvarv
    ctx.log(f"{why}: utkast v{version} tillbaka till S2 (granskningsvarv {state.review_round} "
            f"av {ctx.max_review_rounds}{forced}, {len(requirements)} krav)")
    rs.set_status(state, "revising", "S2_analyse", note=why)
    ctx.save()
    return None


def step_manual(ctx: RunContext) -> rs.RunState | None:
    """Rapportkontroll för ett manuellt reviderat utkast (--manual-draft). MÅSTE ger
    needs_human; annars S3a och ett extra granskningsvarv."""
    import report_writer as rw
    state = ctx.state
    version = state.draft_version
    rs.set_status(state, "reviewing", "S2_manual")
    ctx.save()
    md_path = rs.draft_path(ctx.run_dir, version)
    claims_path = ctx.run_dir / f"02_claims_v{version}.json"
    register = json.loads(claims_path.read_text(encoding="utf-8")) if claims_path.exists() else {"claims": []}
    draft = rw.Draft(version=version, level=ctx.level, ok=True, md_path=md_path,
                     claims_path=claims_path if claims_path.exists() else None,
                     markdown=md_path.read_text(encoding="utf-8"), register=register, complete=True)
    lint = ctx.steps.check(ctx.run_dir, ctx.protocol, draft)
    _lint_file(ctx.run_dir, version).write_text(json.dumps(
        {"version": version, "status": lint.status, "must": len(lint.must), "should": len(lint.should),
         "manual": True, "requirements": lint.requirements()}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    ctx.log(f"rapportkontroll v{version} (manuellt reviderat): {lint.status}, MÅSTE {len(lint.must)}, "
            f"BÖR {len(lint.should)}")
    if lint.status != "PASS":
        return ctx.stop("needs_human", f"MÅSTE-fel i rapportkontrollen av det manuellt reviderade "
                                       f"utkastet v{version}; se 03_lint_v{version}.md")
    ctx.advance("S3a_refcheck")
    return None


def step_refcheck(ctx: RunContext) -> rs.RunState | None:
    rs.set_status(ctx.state, "reviewing", "S3a_refcheck")
    ctx.save()
    if ctx.steps.refcheck is None:
        ctx.log("S3a_refcheck: ingen referenskontroll konfigurerad – hoppas över")
        ctx.advance("S3b_review")
        return None
    version = ctx.state.draft_version
    import source_model as sm
    markdown = rs.draft_path(ctx.run_dir, version).read_text(encoding="utf-8")
    result = ctx.steps.refcheck(ctx.run_dir, markdown, sm.read_sources(ctx.run_dir),
                                _load_claims(ctx.run_dir, version), version)
    ctx.log(f"S3a referenskontroll v{version}: {result.status}, MÅSTE {len(result.must)}, BÖR {len(result.should)}")
    if result.status == "REVISE":
        return _send_back(ctx, result.requirements(), "MÅSTE i referenskontrollen")
    ctx.advance("S3b_review")
    return None


def _counter_round(ctx: RunContext) -> rs.RunState | None:
    """B15 på nivå delbar, en gång per körning, före första granskningen."""
    state = ctx.state
    if ctx.level != "delbar" or state.counter_done or ctx.steps.counter is None:
        return None
    version = state.draft_version
    ctx.log("S3b motbevisvarvet (B15) start")
    res = ctx.steps.counter(ctx.run_dir, ctx.protocol,
                            rs.draft_path(ctx.run_dir, version).read_text(encoding="utf-8"),
                            _load_claims(ctx.run_dir, version), runner=ctx.steps.runner)
    for label, call in res.calls:
        ctx.record(label, call)
    if res.status == "limit":
        return ctx.stop("paused_limit", res.message)
    if res.status != "ok":
        ctx.log(f"S3b motbevisvarvet misslyckades, granskningen fortsätter utan det: {res.message}")
    else:
        ctx.log(f"S3b motbevisvarvet klart: {res.message}")
    state.counter_done = True
    ctx.save()
    return None


def step_review(ctx: RunContext) -> rs.RunState | None:
    state = ctx.state
    rs.set_status(state, "reviewing", "S3b_review")
    ctx.save()
    if ctx.level == "snabb" or ctx.steps.review is None:
        ctx.log("S3b_review: " + ("ingen granskning på nivå snabb" if ctx.level == "snabb"
                                  else "ingen granskare konfigurerad – hoppas över"))
        ctx.advance("S4_deliver")
        return None
    stopped = _counter_round(ctx)
    if stopped is not None:
        return stopped
    version = state.draft_version
    ctx.log(f"S3b granskning av utkast v{version} (ny session"
            + (", manuellt reviderat, extra varv utanför varvtaket)" if state.manual_draft == version else ")"))
    review = ctx.steps.review(ctx.run_dir, ctx.protocol, version, state.review_round + 1,
                              ctx.max_review_rounds, runner=ctx.steps.runner)
    for label, call in review.calls:
        ctx.record(label, call)
    if review.status == "limit":
        return ctx.stop("paused_limit", review.message)
    if review.status != "ok":
        return ctx.stop("needs_human", f"granskningen misslyckades: {review.message}")
    ctx.log(f"S3b granskning v{version}: {review.verdict}, MÅSTE {len(review.must)}, BÖR {len(review.should)}"
            + (f", läste bortfiltrerade {review.read_filtered}" if review.read_filtered else "")
            + (f", låsta mot v{review.locked_to} ({review.degraded} MÅSTE nedgraderade)"
               if review.locked_to is not None else ""))
    if review.verdict == "FAIL":
        return ctx.stop("needs_human", f"granskaren underkände utkast v{version} (FAIL): {review.summary}")
    if review.verdict == "REVISE":
        if review.include_sources:
            import reviewer
            moved = reviewer.include_filtered(ctx.run_dir, review.include_sources,
                                              "granskningen v%d" % version)
            ctx.log(f"S3b urvalsfel: källorna {moved} flyttade till underlaget (B11)")
        requirements = review.requirement_lines()
        ref_json = ctx.run_dir / f"03_refcheck_v{version}.json"
        if ref_json.exists():
            requirements += json.loads(ref_json.read_text(encoding="utf-8")).get("requirements", [])
        return _send_back(ctx, requirements, "granskaren begärde revision")
    ctx.advance("S4_deliver")
    return None


def step_deliver(ctx: RunContext) -> rs.RunState | None:
    state = ctx.state
    version = state.draft_version
    if ctx.steps.deliver is None:
        final = rs.draft_path(ctx.run_dir, version)
        (ctx.run_dir / "final.md").write_text(final.read_text(encoding="utf-8"), encoding="utf-8")
        ctx.log("S4_deliver: ingen leverans konfigurerad – bara final.md")
        return ctx.stop("ready_for_human", f"utkast v{version} klart (bara final.md)")
    result = ctx.steps.deliver(ctx.run_dir, ctx.protocol, version, state.run_id)
    ctx.log(f"S4_deliver: {result.summary()}")
    reviewed = "granskat och godkänt" if ctx.level != "snabb" else "kontrollerat (ingen granskning på nivå snabb)"
    if state.manual_draft == version:
        reviewed = "manuellt reviderat, " + reviewed + " i ett extra granskningsvarv"
        _mark_delivery(ctx.run_dir, version, state.review_round)
        ctx.log(f"S4_deliver: utkast v{version} är manuellt reviderat (markerat i Metod och 04_delivery.json)")
    note = f"utkast v{version} {reviewed}; {result.summary()}"
    stopped = ctx.stop("ready_for_human", note)
    attachments = [result.docx] if result.docx else [result.final_md]
    ctx.notify(f"klar för läsning: {state.run_id}",
               f"Rapporten för {state.run_id} är {reviewed} och klar för läsning.\n\nFråga: {ctx.question}\n\n"
               f"Nivå: {ctx.level}. Utkast v{version}, {state.review_round} granskningsvarv.\n"
               f"Leverans: {result.summary()}\n\nKörkatalog: {ctx.run_dir}\n"
               f"Tokens: in={state.usage['input_tokens']} out={state.usage['output_tokens']}\n",
               attachments)
    return stopped


def _mark_delivery(run_dir: Path, version: int, rounds: int) -> None:
    path = run_dir / "04_delivery.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except json.JSONDecodeError:
        data = {}
    data["manual_draft"] = {"version": version, "after_review_rounds": rounds,
                            "note": "Sista versionen är manuellt reviderad och granskad i ett extra "
                                    "varv utanför varvtaket."}
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


STEP_HANDLERS: dict[str, Callable[[RunContext], rs.RunState | None]] = {
    "S1_collect": step_collect,
    "S2_analyse": step_analyse,
    "S2_manual": step_manual,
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
    return {"ready_for_human": EXIT_OK, "delivered": EXIT_OK, "paused_limit": EXIT_PAUSED,
            "paused_auth": EXIT_PAUSED}.get(state.status, EXIT_HUMAN)
