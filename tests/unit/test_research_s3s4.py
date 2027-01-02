"""
test_research_s3s4.py — fulltext till analytikern (passage_selector), S3a (ref_checker),
S3b (reviewer, counter_round), S4 (delivery), statusmail (notify) och hela flödet med
granskning, revision och leverans. Inga nät- eller modellanrop.
"""

import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT / "clio-research"))
sys.path.insert(0, str(HERE))

import counter_round  # noqa: E402
import delivery  # noqa: E402
import main  # noqa: E402
import notify  # noqa: E402
import passage_selector as ps  # noqa: E402
import pipeline  # noqa: E402
import ref_checker  # noqa: E402
import report_writer as rw  # noqa: E402
import reviewer  # noqa: E402
import run_control  # noqa: E402
import run_state as rs  # noqa: E402
import source_model as sm  # noqa: E402
import test_research_writer as tw  # noqa: E402
from claude_runner import MODEL_ANALYST, MODEL_COLLECTOR, MODEL_REVIEWER, ClaudeResult  # noqa: E402


# ── passage_selector ──────────────────────────────────────────────────────────

def long_text():
    paras = [f"Paragraph {i} about general background matters and history of the field." * 4 for i in range(60)]
    paras[30] = "Witness reliability and classification categories were measured with inter-rater agreement. " * 4
    paras[45] = "Spectral analysis of luminous phenomena in Hessdalen valley showed plasma signatures. " * 4
    paras.append("Conclusions\n\nThe categories overlap in practice. " * 3)
    paras.append("References\n\n[1] Someone (2001). A paper." * 20)
    return "\n\n".join(paras)


def test_short_text_is_shown_whole_and_marked():
    sel = ps.select_passages(3, "Kort text om klassning.", ["klassning"], 10_000)
    assert sel.mode == ps.MODE_FULL and sel.shown_chars == sel.total_chars
    block = ps.render_text_block(sel)
    assert block.startswith("HELA TEXTEN") and "Kort text om klassning." in block


def test_long_text_gets_excerpts_per_subquestion_lexical():
    text = long_text()
    queries = ["Are classification categories reliable?", "inter-rater agreement witness reliability",
               "spectral plasma Hessdalen"]
    sel = ps.select_passages(4, text, queries, 9000, embed_fn=None)
    assert sel.mode == ps.MODE_EXCERPT and sel.method == ps.METHOD_LEXICAL
    assert sel.shown_chars <= 9000
    joined = " ".join(p.text for p in sel.passages)
    assert "inter-rater agreement" in joined and "Hessdalen" in joined
    reasons = {p.reason for p in sel.passages}
    assert "början" in reasons and "slutsats" in reasons and "delfråga A" in reasons
    assert "[1] Someone" not in joined                       # litteraturlistan bort
    block = ps.render_text_block(sel)
    assert block.startswith("UTDRAG") and "tecken utelämnade" in block and "vald för: delfråga B" in block
    # deterministiskt
    assert ps.select_passages(4, text, queries, 9000).to_dict() == sel.to_dict()


def test_embedding_used_and_failure_falls_back():
    text = long_text()
    queries = ["q1", "q2"]

    def embed(texts):
        return [[1.0, 0.0] if "Hessdalen" in t or t == "q1" else [0.0, 1.0] for t in texts]
    sel = ps.select_passages(4, text, queries, 7000, embed, embed(queries))
    assert sel.method == ps.METHOD_EMBED
    assert any("Hessdalen" in p.text and p.reason == "huvudfrågan" for p in sel.passages)

    def broken(texts):
        raise RuntimeError("Ollama nere")
    sel2 = ps.select_passages(4, text, queries, 7000, broken, [[1.0], [1.0]])
    assert sel2.method == ps.METHOD_LEXICAL


def test_allocate_water_fills_by_role():
    alloc = ps.allocate({1: 1000, 2: 100_000, 3: 100_000}, {1: 3.0, 2: 3.0, 3: 1.0}, 60_000)
    assert alloc[1] == 1000 and alloc[2] > alloc[3] and sum(alloc.values()) <= 60_000
    assert sum(alloc.values()) > 59_000


def test_select_for_sources_reads_kallor_and_caches(tmp_path):
    (tmp_path / "kallor").mkdir()
    header = "# [3] Titel\n\n- Källa: x\n\n---\n\n"
    (tmp_path / "kallor" / "k03.md").write_text(header + long_text(), encoding="utf-8")
    (tmp_path / "kallor" / "k07.md").write_text(header + "Kort fulltext.", encoding="utf-8")
    srcs = [tw.source(3, text_path="kallor/k03.md"), tw.source(7, text_path="kallor/k07.md"), tw.source(9)]
    calls = []

    def embed(texts):
        calls.append(len(texts))
        return [[1.0, float(i % 3)] for i, _ in enumerate(texts)]
    sel = ps.select_for_sources(tmp_path, srcs, ["fråga", "delfråga"], 8000, embed_fn=embed)
    assert set(sel) == {3, 7} and sel[7].mode == ps.MODE_FULL and sel[3].mode == ps.MODE_EXCERPT
    assert "# [3]" not in sel[7].passages[0].text                # rubrikhuvudet bort
    assert (tmp_path / ps.CACHE_FILE).exists()
    n_calls = len(calls)
    again = ps.select_for_sources(tmp_path, srcs, ["fråga", "delfråga"], 8000, embed_fn=embed)
    assert len(calls) == n_calls and again[3].to_dict() == sel[3].to_dict()


def test_analyst_prompt_uses_full_text_and_labels(tw_run_dir):
    runner = tw.FakeRunner(tw.response())
    rw.analyse(tw_run_dir, tw.protocol(), runner=runner, today=tw.TODAY, embed_fn=None)
    prompt = runner.calls[0]["prompt"]
    assert "HELA TEXTEN" in prompt and tw.FULLTEXT_3 in prompt
    assert "Texter: 1 källor med HELA TEXTEN och 0 med UTDRAG" in prompt
    assert "UTDRAG betyder" in runner.calls[0]["system"]


def test_analyst_prompt_budget_gives_excerpts(tw_run_dir, monkeypatch):
    (tw_run_dir / "kallor" / "k03.md").write_text(long_text(), encoding="utf-8")
    monkeypatch.setattr(rw, "ANALYST_TEXT_BUDGET", 5000)
    runner = tw.FakeRunner(tw.response())
    rw.analyse(tw_run_dir, tw.protocol(), runner=runner, today=tw.TODAY, embed_fn=None)
    assert "UTDRAG ur fulltexten" in runner.calls[0]["prompt"]


@pytest.fixture
def tw_run_dir(tmp_path):
    sm.write_sources(tmp_path, tw.make_sources())
    (tmp_path / "kallor").mkdir()
    (tmp_path / "kallor" / "k03.md").write_text(tw.FULLTEXT_3, encoding="utf-8")
    return tmp_path


# ── ref_checker ───────────────────────────────────────────────────────────────

class FakeHttp:
    def __init__(self, crossref=None, urls=None):
        self.crossref_map = crossref or {}
        self.urls = urls or {}
        self.calls = []

    def crossref(self, doi):
        self.calls.append(("doi", doi))
        return self.crossref_map.get(doi, (200, {"title": ["Titel " + doi.rsplit("/", 1)[1]]}, None))

    def status(self, url):
        self.calls.append(("url", url))
        return self.urls.get(url, (200, None))


def draft_md(run_dir):
    runner = tw.FakeRunner(tw.response())
    draft = rw.analyse(run_dir, tw.protocol(), runner=runner, today=tw.TODAY, embed_fn=None)
    return draft


def test_refcheck_pass_on_good_draft(tw_run_dir):
    draft = draft_md(tw_run_dir)
    http = FakeHttp(crossref={"10.1000/3": (200, {"title": ["Statistical analysis of UAP"]}, None),
                              "10.1000/7": (200, {"title": ["The UFO Handbook"]}, None)})
    res = ref_checker.check(tw_run_dir, draft.markdown, tw.make_sources(), draft.claims, 1, http=http)
    assert res.status == "PASS", res.requirements()
    assert (tw_run_dir / "03_refcheck_v1.md").exists() and (tw_run_dir / "03_refcheck_v1.json").exists()
    assert ("doi", "10.1000/3") in http.calls


def test_refcheck_must_for_invented_source_and_missing_entry(tw_run_dir):
    draft = draft_md(tw_run_dir)
    md = draft.markdown.replace("Klassningen beror på informationen i rapporterna [3].",
                                "Klassningen beror på informationen i rapporterna [3] [42].")
    claims = draft.claims + [{"id": "P9", "sources": [77], "status": "obelagt"}]
    res = ref_checker.check(tw_run_dir, md, tw.make_sources(), claims, 1, network=False)
    rules = {f.rule.split()[0] for f in res.must}
    assert res.status == "REVISE" and {"K1", "K3"} <= rules
    assert "77" in " ".join(res.requirements())


def test_refcheck_network_findings_are_should_or_notes(tw_run_dir):
    draft = draft_md(tw_run_dir)
    srcs = tw.make_sources()
    http = FakeHttp(crossref={"10.1000/3": (404, None, None),
                              "10.1000/7": (200, {"title": ["Deep learning"]}, None)})
    res = ref_checker.check(tw_run_dir, draft.markdown, srcs, draft.claims, 1, http=http)
    assert res.status == "PASS"
    rules = {f.rule.split()[0] for f in res.should}
    assert {"K5", "K6"} <= rules
    # URL utan DOI: 403 noteras, 404 BÖR, nätfel BÖR – aldrig MÅSTE
    for s in srcs:
        s["doi"] = None
    http = FakeHttp(urls={"https://example.org/3": (403, None), "https://example.org/7": (None, "ConnectTimeout")})
    res = ref_checker.check(tw_run_dir, draft.markdown, srcs, draft.claims, 2, http=http)
    assert res.status == "PASS" and any("403" in n for n in res.notes)
    assert any(f.rule.startswith("K7") for f in res.should)


def test_refcheck_crossref_unreachable_is_note(tw_run_dir):
    draft = draft_md(tw_run_dir)
    http = FakeHttp(crossref={"10.1000/3": (None, None, "ConnectionError"),
                              "10.1000/7": (None, None, "ConnectionError")})
    res = ref_checker.check(tw_run_dir, draft.markdown, tw.make_sources(), draft.claims, 1, http=http)
    assert res.status == "PASS" and not res.should and len(res.notes) == 2


def test_refcheck_k8_belagt_on_unreadable_source(tw_run_dir):
    draft = draft_md(tw_run_dir)
    claims = [{"id": "P5", "sources": [9], "status": "belagt", "quote": "x"}]
    res = ref_checker.check(tw_run_dir, draft.markdown, tw.make_sources(), claims, 1, network=False)
    assert any(f.rule.startswith("K8") for f in res.must)


# ── reviewer ──────────────────────────────────────────────────────────────────

def review_json(verdict="PASS", reqs=(), read=(), include=()):
    return "```json\n" + json.dumps({
        "verdict": verdict, "summary": "Rapporten håller.", "requirements": list(reqs),
        "claims_checked": [{"id": "P1", "result": "håller", "note": "Citatet finns."}],
        "read_filtered": list(read), "include_sources": list(include)}, ensure_ascii=False) + "\n```"


MUST_REQ = {"level": "MÅSTE", "point": 1, "place": "P2", "text": "Citatet stöder inte påståendet."}
SHOULD_REQ = {"level": "BÖR", "point": 6, "place": "Motbild", "text": "Lägg till Rospars."}


def test_parse_review_variants():
    assert reviewer.parse_review(review_json())["verdict"] == "PASS"
    assert reviewer.parse_review(review_json("PASS", [MUST_REQ]))["verdict"] == "REVISE"
    assert reviewer.parse_review(review_json("FAIL"))["verdict"] == "FAIL"
    for bad in ("inget json", review_json("KANSKE"), review_json("REVISE", [SHOULD_REQ]),
                '{"verdict": "PASS", "requirements": [{"level": "KANSKE", "text": "x"}]}'):
        with pytest.raises(reviewer.ReviewFormatError):
            reviewer.parse_review(bad)


def reviewed_run_dir(tw_run_dir):
    draft_md(tw_run_dir)
    filtered = [tw.source(12, title="Bortfiltrerad om klassning", text_path="kallor/k12.md",
                          read_level="fulltext", read_note=None,
                          filtered={"stage": "relevans", "reason": "Bedömd som felträff."},
                          relevance={"role": "felträff", "why": "Annat ämne.", "similarity": 0.3})]
    (tw_run_dir / "kallor" / "k12.md").write_text("Full text of a filtered classification study.", encoding="utf-8")
    sm.write_filtered(tw_run_dir, filtered)
    return tw_run_dir


def test_review_prompt_contents_and_files(tw_run_dir):
    run_dir = reviewed_run_dir(tw_run_dir)
    runner = tw.FakeRunner(review_json("REVISE", [MUST_REQ, SHOULD_REQ]))
    proto = tw.protocol(review_criteria=["Kontrollera GEIPAN-siffrorna."])
    rev = reviewer.review(run_dir, proto, 1, 1, 2, runner=runner, embed_fn=None)
    call = runner.calls[0]
    assert call["role"] == "reviewer" and call["model"] == MODEL_REVIEWER
    for part in ("<<<UTKAST", "Påståenderegistret", "Bortfiltrerad om klassning", "HELA TEXTEN",
                 tw.FULLTEXT_3, "Kontrollera GEIPAN-siffrorna.", "Referenskontroll"):
        assert part in call["prompt"], part
    assert rev.status == "ok" and rev.verdict == "REVISE" and len(rev.must) == 1
    assert rev.requirement_lines()[0].startswith("MÅSTE [granskning p1] P2")
    assert (run_dir / "03_review_v1.md").read_text(encoding="utf-8").count("Citatet stöder inte") == 1


def test_review_reads_filtered_in_second_pass_and_includes(tw_run_dir):
    run_dir = reviewed_run_dir(tw_run_dir)
    runner = tw.FakeRunner(review_json("PASS", read=[12]),
                           review_json("REVISE", [MUST_REQ], include=[12, 99]))
    rev = reviewer.review(run_dir, tw.protocol(), 1, 1, 2, runner=runner, embed_fn=None)
    assert len(runner.calls) == 2
    assert "Full text of a filtered classification study." in runner.calls[1]["prompt"]
    assert rev.read_filtered == [12] and rev.include_sources == [12]       # 99 finns inte
    moved = reviewer.include_filtered(run_dir, rev.include_sources, "test")
    assert moved == [12]
    assert 12 in {s["n"] for s in sm.read_sources(run_dir)}
    assert sm.read_filtered(run_dir) == []
    assert next(s for s in sm.read_sources(run_dir) if s["n"] == 12)["relevance"]["role"] == "direkt"


def test_review_garbage_twice_is_error_and_limit_is_limit(tw_run_dir):
    run_dir = reviewed_run_dir(tw_run_dir)
    rev = reviewer.review(run_dir, tw.protocol(), 1, 1, 2, runner=tw.FakeRunner("x", "y"), embed_fn=None)
    assert rev.status == "error" and "två gånger" in rev.message
    limit = tw.FakeRunner("", status="limit")
    rev = reviewer.review(run_dir, tw.protocol(), 1, 1, 2, runner=limit, embed_fn=None)
    assert rev.status == "limit"


# ── counter_round ─────────────────────────────────────────────────────────────

def test_counter_round_adds_new_sources(tw_run_dir):
    draft = draft_md(tw_run_dir)
    reply = "```json\n" + json.dumps({
        "motfynd": [
            {"title": "Contre-exemple GEIPAN", "url": "https://geipan.fr/rapport", "doi": None,
             "role": "direkt", "why": "Motsäger slutsatsen i P1.", "targets": ["P1"], "query": "geipan"},
            {"title": "Statistical analysis of UAP", "url": "https://example.org/3", "doi": "10.1000/3",
             "role": "direkt", "why": "Dubblett.", "query": "x"},
        ],
        "sokningar": [{"query": "geipan classification", "language": "fr", "where": "WebSearch",
                       "result": "1 träff"}]}) + "\n```"
    runner = tw.FakeRunner(reply)
    fetched = []

    def fetch(srcs, run_dir, level):
        fetched.extend((s["n"], level) for s in srcs)
        return srcs
    res = counter_round.run(tw_run_dir, tw.protocol(), draft.markdown, draft.claims, runner=runner,
                            fetch_fn=fetch, crossref_get=lambda url: None)
    assert res.status == "ok" and [s["n"] for s in res.added] == [10]
    assert runner.calls[0]["model"] == MODEL_COLLECTOR and runner.calls[0]["role"] == "collector"
    assert "Kort svar" in runner.calls[0]["prompt"] and "Statistical analysis of UAP" in runner.calls[0]["prompt"]
    assert fetched == [(10, "delbar")]
    added = next(s for s in sm.read_sources(tw_run_dir) if s["n"] == 10)
    assert added["phase_found"] == "motbevis"
    md = (tw_run_dir / "03_counter.md").read_text(encoding="utf-8")
    assert "geipan classification" in md and "DOI finns redan" in md


def test_counter_round_bad_reply_is_error(tw_run_dir):
    draft = draft_md(tw_run_dir)
    res = counter_round.run(tw_run_dir, tw.protocol(), draft.markdown, draft.claims,
                            runner=tw.FakeRunner("nej", "nej igen"))
    assert res.status == "error" and len(sm.read_sources(tw_run_dir)) == 3


# ── delivery ──────────────────────────────────────────────────────────────────

def test_delivery_word_copy_and_qdrant(tw_run_dir, monkeypatch):
    draft_md(tw_run_dir)
    (tw_run_dir / "03_review_v1.md").write_text("# Granskning", encoding="utf-8")
    monkeypatch.setenv("CLIO_DOCX_PROFILE", "research")
    words, indexed = [], []

    def word(md, level, profile, created):
        words.append((md.name, level, profile))
        out = md.with_suffix(".docx")
        out.write_bytes(b"docx")
        return out
    target = tw_run_dir / "dropbox" / "21_UFO"
    target.mkdir(parents=True)
    proto = tw.protocol(niva="delbar", output={"save_to": str(target)})
    res = delivery.deliver(tw_run_dir, proto, 1, "run1", word_fn=word,
                           index_fn=lambda *a: indexed.append(a), today="2026-12-24")
    assert words == [("final.md", "delbar", "research"), ("final_bilagor.md", "delbar", "research")]
    assert (res.copied_to / "clio-research-021_bilagor.docx").exists()
    assert res.copied_to == target / "v2_2026-12-24"
    assert (res.copied_to / "clio-research-021.docx").exists()
    assert (res.copied_to / "clio-research-021_granskning.md").exists()
    assert indexed and res.indexed and not res.problems
    assert json.loads((tw_run_dir / "04_delivery.json").read_text(encoding="utf-8"))["profile"] == "research"


def test_delivery_tolerates_word_and_qdrant_failure(tw_run_dir):
    draft_md(tw_run_dir)

    def word(*a):
        raise rw.WordError("node saknas")

    def index(*a):
        raise ConnectionError("Qdrant nere")
    res = delivery.deliver(tw_run_dir, tw.protocol(), 1, "run1", word_fn=word, index_fn=index)
    assert res.final_md.exists() and res.docx is None and not res.indexed
    assert len(res.problems) == 2 and res.copied_to is None


def test_delivery_save_to_from_outputpaths(tw_run_dir, monkeypatch):
    root = tw_run_dir / "Dropbox"
    (root / "projekt" / "21_UFO").mkdir(parents=True)
    monkeypatch.setenv("CLIO_DROPBOX_ROOT", str(root))
    (tw_run_dir / "protocol.md").write_text(
        "## OUTPUTPATHS\n\n```\nRapport (Markdown):  Dropbox/projekt/21_UFO/clio-research-021.md\n```\n",
        encoding="utf-8")
    assert delivery.resolve_save_to(tw_run_dir, tw.protocol()) == root / "projekt" / "21_UFO"
    (tw_run_dir / "protocol.md").write_text("Rapport (Markdown):  Dropbox/finns/inte/x.md\n", encoding="utf-8")
    assert delivery.resolve_save_to(tw_run_dir, tw.protocol()) is None


# ── notify ────────────────────────────────────────────────────────────────────

def test_notify_disabled_and_missing_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("CLIO_RESEARCH_MAIL", "0")
    assert notify.send_status("x", "y") is False
    monkeypatch.setenv("CLIO_RESEARCH_MAIL", "1")
    monkeypatch.setattr(notify, "mail_dir", lambda: None)
    assert notify.send_status("x", "y") is False


def test_notify_runs_subprocess_without_api_key(monkeypatch, tmp_path):
    monkeypatch.setenv("CLIO_RESEARCH_MAIL", "1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-hemlig")
    monkeypatch.setattr(notify, "mail_dir", lambda: tmp_path)
    att = tmp_path / "final.docx"
    att.write_bytes(b"x")
    seen = {}

    class Done:
        returncode, stderr = 0, ""

    def run(cmd, cwd, env, **kw):
        seen.update(cmd=cmd, cwd=cwd, env=env)
        return Done()
    assert notify.send_status("klar", "Rapporten är klar.", [att, tmp_path / "saknas.docx"], runner=run)
    job = json.loads(seen["env"]["CLIO_MAIL_JOB"])
    assert "ANTHROPIC_API_KEY" not in seen["env"] and seen["cwd"] == str(tmp_path)
    assert job["subject"] == "[clio-research] klar" and job["attachments"] == [str(att)]
    assert job["to"] == notify.RECIPIENT

    class Fail:
        returncode, stderr = 1, "SMTP-fel"
    assert notify.send_status("x", "y", runner=lambda *a, **k: Fail()) is False


# ── Hela flödet ───────────────────────────────────────────────────────────────

class Runner:
    """Svar per roll i tur och ordning."""

    def __init__(self, **by_role):
        self.by_role = {k: list(v) for k, v in by_role.items()}
        self.calls = []

    def __call__(self, role, prompt, model, workdir, system_prompt=None, **kw):
        self.calls.append((role, model))
        text = self.by_role[role].pop(0)
        if text == "LIMIT":
            return ClaudeResult("limit", message="You've hit your usage limit", model=model)
        return ClaudeResult("ok", text=text, model=model, usage={"input_tokens": 10, "output_tokens": 5})


class Collect:
    def __call__(self, run_dir, protocol, runner=None):
        import collector
        sm.write_sources(run_dir, tw.make_sources())
        (Path(run_dir) / "kallor").mkdir(exist_ok=True)
        (Path(run_dir) / "kallor" / "k03.md").write_text(tw.FULLTEXT_3, encoding="utf-8")
        return collector.CollectResult("ok", message="3 källor", counts={"sources": 3})


class Notes:
    def __init__(self):
        self.sent = []

    def __call__(self, subject, body, attachments=None):
        self.sent.append((subject, attachments))
        return True


def flow_steps(runner, notes, counter=None, refcheck=None):
    import functools
    return main.Steps(
        runner=runner, collect=Collect(),
        analyse=functools.partial(rw.analyse, embed_fn=None), revise=functools.partial(rw.revise, embed_fn=None),
        check=rw.check,
        refcheck=refcheck or functools.partial(ref_checker.check, network=False),
        review=functools.partial(reviewer.review, embed_fn=None),
        counter=counter or (lambda run_dir, protocol, md, claims, runner: counter_round.CounterResult(
            "ok", message="0 fynd", calls=[("S3b_counter/1", runner("collector", "", MODEL_COLLECTOR, run_dir))])),
        deliver=lambda run_dir, protocol, version, run_id: delivery.deliver(
            run_dir, protocol, version, run_id, word_fn=lambda *a: None, index_fn=lambda *a: None),
        notify=notes)


@pytest.fixture
def env(tmp_path, monkeypatch):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    runs = tmp_path / "runs"
    monkeypatch.setenv("CLIO_RESEARCH_RUNS_DIR", str(runs))
    monkeypatch.setattr(run_control, "INBOX_DIR", inbox)
    proto = dict(tw.PROTOCOL, hypothesis=None, search_strategy={"phases": []}, output={})
    proto["question"] = dict(proto["question"], keywords_primary={"en": ["uap"]})
    (inbox / "clio-research-021.json").write_text(json.dumps(proto, ensure_ascii=False), encoding="utf-8")
    return {"inbox": inbox, "runs": runs}


def start(env, niva):
    return main.start_run("clio-research-021", env["inbox"], env["runs"], niva=niva)


def test_delbar_counter_review_revise_then_pass(env):
    state, run_dir, protocol = start(env, "delbar")
    runner = Runner(analyst=[tw.response(), tw.response()], collector=['{"motfynd": []}'],
                    reviewer=[review_json("REVISE", [MUST_REQ]), review_json("PASS", [SHOULD_REQ])])
    notes = Notes()
    state = main.run_pipeline(state, run_dir, protocol, flow_steps(runner, notes))
    assert state.status == "ready_for_human", state.history[-1]
    assert state.draft_version == 2 and state.review_round == 1 and state.counter_done
    assert [r for r, _ in runner.calls] == ["analyst", "collector", "reviewer", "analyst", "reviewer"]
    req = json.loads((run_dir / "03_requirements_v1.json").read_text(encoding="utf-8"))
    assert any("Citatet stöder inte" in r for r in req["requirements"])
    assert (run_dir / "03_review_v2.md").exists() and (run_dir / "final.md").exists()
    assert [s for s, _ in notes.sent][0].startswith("start:") and notes.sent[-1][0].startswith("klar för läsning")
    log = (run_dir / rs.LOG_FILE).read_text(encoding="utf-8")
    assert f"S3b_review/v1.1.1  {MODEL_REVIEWER}" in log and "motbevisvarvet klart" in log


def test_standard_review_revise_twice_needs_human(env):
    state, run_dir, protocol = start(env, "standard")
    runner = Runner(analyst=[tw.response(), tw.response()],
                    reviewer=[review_json("REVISE", [MUST_REQ]),
                              review_json("REVISE", [dict(MUST_REQ, previous="K1")])])
    notes = Notes()
    state = main.run_pipeline(state, run_dir, protocol, flow_steps(runner, notes))
    assert state.status == "needs_human" and main.exit_code(state) == 4
    assert "efter 1 granskningsvarv" in state.history[-1]["note"]
    assert "collector" not in [r for r, _ in runner.calls]               # inget motbevisvarv på standard
    assert notes.sent[-1][0].startswith("needs_human")


def test_review_fail_stops(env):
    state, run_dir, protocol = start(env, "standard")
    runner = Runner(analyst=[tw.response()], reviewer=[review_json("FAIL")])
    state = main.run_pipeline(state, run_dir, protocol, flow_steps(runner, Notes()))
    assert state.status == "needs_human" and "FAIL" in state.history[-1]["note"]
    assert not (run_dir / "final.md").exists()


def test_snabb_skips_review_and_refcheck_must_revises(env):
    state, run_dir, protocol = start(env, "snabb")
    calls = []

    def refcheck(run_dir, md, sources, claims, version):
        calls.append(version)
        res = ref_checker.RefcheckResult(version)
        if version == 1:
            import report_lint as rl
            res.findings.append(rl.Finding(rl.MUST, "K3 okänd källa", "text", "Ta bort [42]."))
        return res
    runner = Runner(analyst=[tw.response(), tw.response()])
    state = main.run_pipeline(state, run_dir, protocol, flow_steps(runner, Notes(), refcheck=refcheck))
    assert state.status == "ready_for_human" and calls == [1, 2]
    assert "reviewer" not in [r for r, _ in runner.calls]
    assert "Ta bort [42]" in (run_dir / "03_requirements_v1.json").read_text(encoding="utf-8")


def test_review_limit_pauses_and_resumes(env):
    state, run_dir, protocol = start(env, "standard")
    runner = Runner(analyst=[tw.response()], reviewer=["LIMIT", review_json("PASS")])
    notes = Notes()
    state = main.run_pipeline(state, run_dir, protocol, flow_steps(runner, notes))
    assert state.status == "paused_limit" and state.paused_step == "S3b_review"
    assert notes.sent[-1][0].startswith("paused_limit")
    state, run_dir, protocol = main.open_run(state.run_id, env["runs"])
    assert main.prepare_resume(state, run_dir)
    state = main.run_pipeline(state, run_dir, protocol, flow_steps(runner, notes))
    assert state.status == "ready_for_human" and state.draft_version == 1


def test_counter_limit_pauses_before_review(env):
    state, run_dir, protocol = start(env, "delbar")

    def counter(run_dir, protocol, md, claims, runner):
        return counter_round.CounterResult("limit", message="prenumerationsgräns")
    runner = Runner(analyst=[tw.response()])
    state = main.run_pipeline(state, run_dir, protocol, flow_steps(runner, Notes(), counter=counter))
    assert state.status == "paused_limit" and not state.counter_done


def test_save_to_flag_lands_in_protocol(env, tmp_path):
    state, run_dir, protocol = main.start_run("clio-research-021", env["inbox"], env["runs"],
                                              save_to=str(tmp_path / "ut"))
    assert protocol["output"]["save_to"] == str(tmp_path / "ut")
    assert json.loads((run_dir / "protocol.json").read_text(encoding="utf-8"))["output"]["save_to"]


# ── embedder (batch) ──────────────────────────────────────────────────────────

def test_embedder_batches_and_falls_back(monkeypatch):
    import types
    import embedder
    calls = []

    class Client:
        def __init__(self, host):
            pass

        def embed(self, model, input):
            calls.append(("batch", len(input)))
            if fail["batch"]:
                raise RuntimeError("gammal server")
            return {"embeddings": [[1.0, float(len(t))] for t in input]}

        def embeddings(self, model, prompt):
            calls.append(("one", 1))
            return {"embedding": [0.0, float(len(prompt))]}
    fail = {"batch": False}
    monkeypatch.setitem(sys.modules, "ollama", types.SimpleNamespace(Client=Client))
    monkeypatch.setattr(embedder, "BATCH_SIZE", 2)
    assert embedder.embed(["a", "bb", "ccc"]) == [[1.0, 1.0], [1.0, 2.0], [1.0, 3.0]]
    assert calls == [("batch", 2), ("batch", 1)]
    fail["batch"] = True
    calls.clear()
    assert embedder.embed(["a", "bb"]) == [[0.0, 1.0], [0.0, 2.0]]
    assert calls[-2:] == [("one", 1), ("one", 1)]


def test_delivery_control_fields_profile_and_fallback(tw_run_dir, monkeypatch):
    draft_md(tw_run_dir)
    monkeypatch.delenv("CLIO_DOCX_PROFILE", raising=False)
    out_dir = tw_run_dir / "ut" / "v2_2026-12-24"
    (tw_run_dir / "protocol.md").write_text(
        "## OUTPUTPATHS\n\nStyrfält (output):\n\n```\nword: true\nsave_to: " + str(out_dir).replace("\\", "/")
        + "\n```\n", encoding="utf-8")
    assert delivery.control_fields(tw_run_dir) == {"word": True, "save_to": str(out_dir).replace("\\", "/")}
    tried = []

    def word(md, level, profile, created):
        tried.append(profile)
        if profile == "research":
            raise rw.WordError("okänd profil")
        out = md.with_suffix(".docx")
        out.write_bytes(b"x")
        return out
    proto = tw.protocol(output={"profile": "research"})
    res = delivery.deliver(tw_run_dir, proto, 1, "r", word_fn=word, index_fn=lambda *a: None, today="2026-12-24")
    assert tried == ["research", "aiab", "aiab"] and res.profile == "aiab" and res.docx
    assert res.copied_to == Path(str(out_dir).replace("\\", "/"))    # slutar på v2_ – ingen extra nivå
    assert (res.copied_to / "clio-research-021.md").exists()


def test_child_env_raises_output_ceiling_per_model():
    import claude_runner as cr
    env = cr.build_env({"ANTHROPIC_API_KEY": "x", "PATH": "/bin"}, model=cr.MODEL_ANALYST)
    assert env[cr.MAX_OUTPUT_ENV] == "128000" and "ANTHROPIC_API_KEY" not in env
    assert cr.build_env({}, model=cr.MODEL_COLLECTOR)[cr.MAX_OUTPUT_ENV] == "64000"
    assert cr.MAX_OUTPUT_ENV not in cr.build_env({})
    seen = {}

    def run(cmd, **kw):
        seen.update(kw["env"])

        class Done:
            stdout, returncode = '{"result": "ok"}', 0
        return Done()
    cr.run_claude("analyst", "p", cr.MODEL_ANALYST, Path("."), runner=run)
    assert seen[cr.MAX_OUTPUT_ENV] == "128000"
    # rapportkontrollen räknar med modellens tak, inte 32 000
    draft = rw.Draft(1, "delbar", True, result=ClaudeResult("ok", model=cr.MODEL_ANALYST,
                                                            usage={"output_tokens": 40000}))
    assert draft.response_meta()["ceiling"] == 128000


def test_http_doi_lookup_datacite_fallback_and_429_retry(monkeypatch):
    monkeypatch.setattr(ref_checker.time, "sleep", lambda s: None)

    class Resp:
        def __init__(self, code, data=None, headers=None):
            self.status_code, self._data, self.headers = code, data, headers or {}

        def json(self):
            return self._data

    class Session:
        def __init__(self, answers):
            self.answers, self.headers, self.urls = answers, {}, []

        def get(self, url, headers=None, timeout=None):
            self.urls.append(url)
            return self.answers.pop(0)

    sess = Session([Resp(429, headers={"Retry-After": "1"}), Resp(404),
                    Resp(200, {"data": {"attributes": {"titles": [{"title": "Zenodo-rapport"}]}}})])
    http = ref_checker.Http(session=sess)
    status, item, err = http.crossref("10.5281/zenodo.1")
    assert status == 200 and item["title"] == ["Zenodo-rapport"] and item["registry"] == "datacite"
    assert sess.urls[0] == sess.urls[1] and "api.datacite.org" in sess.urls[2]
    http = ref_checker.Http(session=Session([Resp(404), Resp(404)]))
    assert http.crossref("10.1/x")[0] == 404


def test_saved_response_is_reused_and_unnumbered_filtered_sorts(tw_run_dir):
    sm.write_filtered(tw_run_dir, [
        tw.source(12, title="B", filtered={"stage": "relevans", "reason": "x"},
                  relevance={"role": "felträff", "why": "x", "similarity": 0.3})])
    data = json.loads((tw_run_dir / sm.FILTERED_FILE).read_text(encoding="utf-8"))
    extra = dict(data["sources"][0], n=None, source_id="openalex:W99", title="A")
    data["sources"].append(extra)
    (tw_run_dir / sm.FILTERED_FILE).write_text(json.dumps(data), encoding="utf-8")
    (tw_run_dir / "02_response_v1.txt").write_text(tw.response(), encoding="utf-8")
    runner = tw.FakeRunner()
    draft = rw.analyse(tw_run_dir, tw.protocol(niva="delbar"), runner=runner, today=tw.TODAY, embed_fn=None)
    assert runner.calls == [] and draft.ok
    assert "| - | A |" in draft.markdown


# ── Webbfynd: DOI ur Zenodo-länk, DataCite som reserv ─────────────────────────

def test_web_find_zenodo_url_gets_datacite_metadata():
    import collector
    assert collector.doi_from_url("https://zenodo.org/records/10590202") == "10.5281/zenodo.10590202"
    assert collector.doi_from_url("https://doi.org/10.31275/20222681") == "10.31275/20222681"
    assert collector.doi_from_url("https://example.org/x") is None
    seen = []

    def dc_get(url):
        seen.append(url)
        return {"attributes": {"titles": [{"title": "Abilities and Limitations of Eyewitnesses"}],
                               "creators": [{"name": "Rospars, Jean-Pierre"}], "publicationYear": 2014,
                               "url": "https://zenodo.org/records/10590202",
                               "descriptions": [{"descriptionType": "Abstract", "description": "Vittnen."}]}}
    find = {"url": "https://zenodo.org/records/10590202", "title": "Abilities", "role": "direkt", "why": "vittnen"}
    new, rejected = collector.web_sources([find], [], "delbar", crossref_get=lambda url: None, datacite_get=dc_get)
    assert not rejected and seen == ["https://api.datacite.org/dois/10.5281/zenodo.10590202"]
    src = new[0]
    assert src["authors"] == ["Rospars, Jean-Pierre"] and src["year"] == 2014
    assert src["doi"] == "10.5281/zenodo.10590202" and src["read_level"] == "sammanfattning"


def test_web_find_unknown_doi_with_url_falls_back_to_url():
    import collector
    find = {"url": "https://zenodo.org/records/1", "title": "Rapport", "role": "analogi", "why": "x"}
    new, rejected = collector.web_sources([find], [], "delbar", crossref_get=lambda url: None,
                                          datacite_get=lambda url: None)
    assert not rejected and new[0]["database"] == "webb" and new[0]["doi"] == "10.5281/zenodo.1"


def test_reviewer_sees_protocol_background():
    import reviewer
    lines = reviewer._view_lines({"protocol_id": "p", "question": {"natural_language": "Fråga?"},
                                  "context": "En manuell kontroll 2026-11-10 visade X."})
    assert "Bakgrund:" in lines and any("manuell kontroll" in x for x in lines)


# ── Förbrukning: revisionen ser text bara för fokuskällorna ──────────────────

def test_revision_focus_and_prompt():
    import report_writer as rw
    sources = [{"n": i, "title": f"T{i}", "text_path": f"kallor/k{i}.md", "relevance": {"role": "direkt"},
                "fetch": {"excerpt": "x" * 50}} for i in range(1, 8)]
    sources[5]["phase_found"] = "motbevis"
    sources[6]["relevance"] = {"role": "direkt", "why": "Intagen av granskaren (urvalsfel): x"}
    focus = rw.revision_focus(sources, "Text [1], [2–3].", {"claims": [{"sources": [4]}]},
                              ["För in [5] i avsnitt E."])
    assert focus == {1, 2, 3, 4, 5, 6, 7}
    focus = rw.revision_focus(sources, "Text [1].", {}, [])
    assert focus == {1, 6, 7}
    block = rw.source_block(sources[1], None, text=False)
    assert rw.NOT_IN_REVISION in block and "<<<TEXT" not in block
    assert rw._refs("[12, 14] och [3-5] men inte [1–99]") == {12, 14, 3, 4, 5}


# ── S1-connectorer: arXiv och CORE ────────────────────────────────────────────

ARXIV_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
 <entry>
  <id>http://arxiv.org/abs/2502.06794v2</id>
  <published>2025-02-10T00:00:00Z</published>
  <title>A Review of Government
   UAP Programs</title>
  <summary>We review programs.</summary>
  <author><name>A. Author</name></author>
  <link title="pdf" href="http://arxiv.org/pdf/2502.06794v2" rel="related"/>
 </entry>
</feed>"""


def test_arxiv_connector_parses_feed_and_is_registered():
    from connectors import arxiv
    import search_runner
    import protocol_parser
    hits = arxiv.search("UAP", 5, get=lambda url, params: ARXIV_FEED)
    assert len(hits) == 1
    h = hits[0]
    assert h["title"] == "A Review of Government UAP Programs" and h["year"] == 2025
    assert h["doi"] == "10.48550/arxiv.2502.06794" and h["url"] == "https://arxiv.org/abs/2502.06794"
    assert h["authors"] == ["A. Author"] and h["source_type"] == "preprint"
    assert search_runner.CONNECTOR_MAP["arxiv"] is arxiv.search
    assert protocol_parser._connector("arXiv") == "arxiv"
    assert arxiv.search("x", get=lambda url, params: (_ for _ in ()).throw(OSError("nät"))) == []
    import source_model as sm
    assert sm.from_raw_hit(h)["database"] == "arxiv"


def test_core_normalize_tolerates_empty_lists():
    from connectors import core_api
    item = {"title": "T", "authors": None, "sourceFulltextUrls": [], "journals": [None, {"title": "J"}],
            "yearPublished": "2020"}
    out = core_api._normalize(item)
    assert out["fulltext_url"] is None and out["journal"] == "J" and out["authors"] == []


# ── Manuellt reviderat utkast (--manual-draft) ───────────────────────────────

def _needs_human_after_rounds(env):
    state, run_dir, protocol = start(env, "standard")
    runner = Runner(analyst=[tw.response(), tw.response()],
                    reviewer=[review_json("REVISE", [MUST_REQ]),
                              review_json("REVISE", [dict(MUST_REQ, previous="K1")])])
    state = main.run_pipeline(state, run_dir, protocol, flow_steps(runner, Notes()))
    assert state.status == "needs_human" and state.draft_version == 2
    manual = run_dir.parent / "manual"
    manual.mkdir()
    (manual / "v3.md").write_text((run_dir / "02_draft_v2.md").read_text(encoding="utf-8"), encoding="utf-8")
    (manual / "v3.json").write_text((run_dir / "02_claims_v2.json").read_text(encoding="utf-8"), encoding="utf-8")
    return state, run_dir, manual


def test_manual_draft_pass_is_delivered_and_marked(env):
    state, run_dir, manual = _needs_human_after_rounds(env)
    runner = Runner(reviewer=[review_json("PASS", [SHOULD_REQ])])
    notes = Notes()
    code = main.cmd_resume(state.run_id, force=True, steps=flow_steps(runner, notes),
                           manual_draft=str(manual / "v3.md"), manual_claims=str(manual / "v3.json"))
    state = rs.load_state(run_dir)
    assert code == 0 and state.status == "ready_for_human" and state.manual_draft == 3
    assert [r for r, _ in runner.calls] == ["reviewer"]                    # ingen ny analys
    final = (run_dir / "final.md").read_text(encoding="utf-8")
    assert "Manuell revision: version 3 är reviderad av en människa efter 1 granskningsvarv" in final
    claims = json.loads((run_dir / "02_claims_v3.json").read_text(encoding="utf-8"))
    assert claims["draft"] == 3 and claims["manual"] is True
    delivery_json = json.loads((run_dir / "04_delivery.json").read_text(encoding="utf-8"))
    assert delivery_json["manual_draft"]["version"] == 3
    log = (run_dir / rs.LOG_FILE).read_text(encoding="utf-8")
    assert "manuellt reviderat utkast importerat som v3" in log and "extra varv utanför varvtaket" in log
    assert "manuellt reviderat" in state.history[-1]["note"]
    assert notes.sent[-1][0].startswith("klar för läsning")


def test_manual_draft_revise_goes_to_needs_human_without_revision(env):
    state, run_dir, manual = _needs_human_after_rounds(env)
    runner = Runner(reviewer=[review_json("REVISE", [dict(MUST_REQ, previous="K1")])])
    code = main.cmd_resume(state.run_id, force=True, steps=flow_steps(runner, Notes()),
                           manual_draft=str(manual / "v3.md"))             # registret från v2 kopieras
    state = rs.load_state(run_dir)
    assert code == 4 and state.status == "needs_human" and state.draft_version == 3
    assert "ingen automatisk revision" in state.history[-1]["note"]
    assert [r for r, _ in runner.calls] == ["reviewer"]
    assert json.loads((run_dir / "02_claims_v3.json").read_text(encoding="utf-8"))["copied_from"] == 2
    assert json.loads((run_dir / "03_requirements_v3.json").read_text(encoding="utf-8"))["manual"] is True
    assert not (run_dir / "final.md").exists()


def test_manual_draft_requires_force_needs_human_and_valid_claims(env, capsys):
    state, run_dir, manual = _needs_human_after_rounds(env)
    assert main.cmd_resume(state.run_id, manual_draft=str(manual / "v3.md")) == main.EXIT_PROTOCOL
    (manual / "bad.json").write_text("{inte json", encoding="utf-8")
    assert main.cmd_resume(state.run_id, force=True, manual_draft=str(manual / "v3.md"),
                           manual_claims=str(manual / "bad.json")) == main.EXIT_PROTOCOL
    assert rs.load_state(run_dir).draft_version == 2                        # inget importerat
    state = rs.load_state(run_dir)
    state.status = "ready_for_human"
    rs.save_state(state, run_dir)
    assert main.cmd_resume(state.run_id, force=True, manual_draft=str(manual / "v3.md")) == main.EXIT_PROTOCOL
    assert "kräver status needs_human" in capsys.readouterr().out


# ── Läsomfånget: revisionen ser minst granskarens avsnitt (009 v6, 004 v5) ────

import read_scope as rsc  # noqa: E402


def test_merge_windows_is_union_with_reviewer_positions():
    text = long_text()
    body = ps.strip_references(text)
    analyst = ps.select_passages(3, text, ["fråga"], 3000)
    start = body.index("Spectral analysis")
    merged = rsc.merge_windows(3, text, analyst, [[start, start + 400], [0, 100]])
    assert merged.mode == ps.MODE_EXCERPT and merged.shown_chars >= analyst.shown_chars + 300
    for p in analyst.passages:                       # inget av analytikerns urval försvinner
        assert any(m.start <= p.start and p.end <= m.end for m in merged.passages)
    hit = next(m for m in merged.passages if m.start <= start < m.end)
    assert "granskarens utdrag" in hit.reason and hit.text == body[hit.start:hit.end]
    whole = rsc.merge_windows(3, text, analyst, [[0, len(body)]])
    assert whole.mode == ps.MODE_FULL and whole.shown_chars == len(body)
    assert rsc.merge_windows(3, text, analyst, []) is analyst


def test_scope_conflicts_flag_missing_in_excerpt_claims():
    report = ("Utdraget ur [3] omfattar 8 441 av 328 540 tecken, och avsnitt 3.7 om Kina saknas. "
              "Kapitlet om Japan ingår inte i de utdrag vi har [5]. Klassningen beror på informationen [3]. "
              "Metoden saknas i utdragen ur [9].")
    reviewer_scope = {3: {"shown": 23008, "total": 328540, "windows": [[0, 23008]]},
                      5: {"shown": 900, "total": 900, "windows": [[0, 900]]}}
    found = rsc.scope_sentences(report, reviewer_scope)
    assert set(found) == {3, 5}                      # [9]: granskaren har ingen text
    assert len(found[3]) == 1                        # meningen utan läsomfång flaggas inte
    reqs = rsc.scope_conflicts(report, reviewer_scope, {})
    assert len(reqs) == 2 and all(r.startswith("MÅSTE: [") for r in reqs)
    assert "23008 av 328540" in reqs[0] and "8 441 av 328 540" in reqs[0]


def test_revision_gets_reviewer_windows_and_scope_requirement(tw_run_dir, monkeypatch):
    (tw_run_dir / "kallor" / "k03.md").write_text(long_text(), encoding="utf-8")
    monkeypatch.setattr(rw, "ANALYST_TEXT_BUDGET", 3000)
    monkeypatch.setattr(rw, "REVISION_TEXT_BUDGET", 3000)
    scope_report = tw.REPORT.replace(
        "Klassningen beror på informationen i rapporterna [3].",
        "Klassningen beror på informationen i rapporterna [3]. Avsnittet om spektralanalys saknas "
        "i utdragen ur [3].")
    runner = tw.FakeRunner(tw.response(report=scope_report))
    rw.analyse(tw_run_dir, tw.protocol(), runner=runner, today=tw.TODAY, embed_fn=None)
    shown_v1 = rsc.load_shown(tw_run_dir, rsc.SHOWN_FILE, 1)
    assert shown_v1[3]["mode"] == ps.MODE_EXCERPT and shown_v1[3]["shown"] <= 3000

    rev_runner = tw.FakeRunner(review_json("REVISE", [MUST_REQ]))
    reviewer.review(tw_run_dir, tw.protocol(), 1, 1, 2, runner=rev_runner, embed_fn=None)
    assert "Analytikern såg: " in rev_runner.calls[0]["prompt"]
    review_scope = rsc.load_shown(tw_run_dir, rsc.REVIEW_FILE, 1)
    assert review_scope[3]["shown"] > shown_v1[3]["shown"]      # granskaren ser mer (hela texten)

    rev = tw.FakeRunner(tw.response())
    rw.revise(tw_run_dir, tw.protocol(), ["MÅSTE [granskning p1] Fynd: citatet ur [3] stämmer inte."],
              previous=1, runner=rev, today=tw.TODAY, embed_fn=None)
    prompt = rev.calls[0]["prompt"]
    assert "Spectral analysis of luminous phenomena" in prompt
    assert "MÅSTE: [3] Rapporten säger att text saknas i utdragen" in prompt
    shown_v2 = rsc.load_shown(tw_run_dir, rsc.SHOWN_FILE, 2)
    assert shown_v2[3]["shown"] >= review_scope[3]["shown"]
    assert "granskarens utdrag" in rev.calls[0]["prompt"] or shown_v2[3]["mode"] == ps.MODE_FULL


def test_revision_without_review_file_is_unchanged(tw_run_dir):
    runner = tw.FakeRunner(tw.response())
    rw.analyse(tw_run_dir, tw.protocol(), runner=runner, today=tw.TODAY, embed_fn=None)
    rev = tw.FakeRunner(tw.response())
    rw.revise(tw_run_dir, tw.protocol(), ["MÅSTE: x [3]"], previous=1, runner=rev, today=tw.TODAY,
              embed_fn=None)
    assert "MÅSTE: [3] Rapporten säger" not in rev.calls[0]["prompt"]
    assert (tw_run_dir / "02_shown_v2.json").exists()
