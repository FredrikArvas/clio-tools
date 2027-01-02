"""
test_research_lock.py — låsta krav från granskningsvarv 2 (review_lock), --resume --force,
R15, paused_auth och CLIO_RESEARCH_REVIEW_MODEL. Inga nät- eller modellanrop.
"""

import json
import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent.parent / "clio-research"))
sys.path.insert(0, str(HERE))

import claude_runner as cr  # noqa: E402
import main  # noqa: E402
import review_lock as lock  # noqa: E402
import reviewer  # noqa: E402
import run_state as rs  # noqa: E402
import test_research_writer as tw  # noqa: E402
from test_research_lint import good_report, lint, rules  # noqa: E402
from test_research_s3s4 import (MUST_REQ, Notes, Runner, env, flow_steps, review_json,  # noqa: E402,F401
                                start, tw_run_dir)

OLD = ("# T\n\n## Fynd\n\nOförändrad mening om klassning [3]. Studien omfattar 272 artiklar.\n\n"
       "| Id | Påstående |\n|---|---|\n| P1 | Gammal rad |\n")
NEW = OLD.replace("272 artiklar", "350 artiklar") + "\nEn helt ny slutsats om Japan.\n"


def must(text="Fel.", place="Fynd", **extra):
    return dict({"level": "MÅSTE", "point": 1, "place": place, "text": text}, **extra)


def two_versions(run_dir: Path, previous_reqs, verdict="REVISE", claims_new=None):
    (run_dir / "02_draft_v1.md").write_text(OLD, encoding="utf-8")
    (run_dir / "02_draft_v2.md").write_text(NEW, encoding="utf-8")
    old = [{"id": "P1", "claim": "Studien omfattar artiklarna", "status": "belagt"}]
    (run_dir / "02_claims_v1.json").write_text(json.dumps({"claims": old}), encoding="utf-8")
    (run_dir / "02_claims_v2.json").write_text(json.dumps({"claims": claims_new or old}), encoding="utf-8")
    (run_dir / "03_review_v1.json").write_text(json.dumps(
        {"verdict": verdict, "requirements": previous_reqs}), encoding="utf-8")
    return lock.load_baseline(run_dir, 2)


def test_first_review_has_no_lock(tmp_path):
    (tmp_path / "02_draft_v1.md").write_text(OLD, encoding="utf-8")
    assert lock.load_baseline(tmp_path, 1) is None


def test_only_open_previous_or_changed_text_stays_must(tmp_path):
    base = two_versions(tmp_path, [must("P1 saknar citat.", "P1"),
                                   {"level": "BÖR", "text": "Kosmetik."}])
    assert list(base.requirements) == ["K1"] and base.version == 1
    reqs = [
        must("P1 saknar fortfarande citat.", "P1", previous="K1"),      # kvar sedan förra
        must(quote="Studien omfattar 350 artiklar."),                   # ändrad mening
        must(quote="En helt **ny** slutsats om Japan"),                 # ny mening, annan markdown
        must(quote="Oförändrad mening om klassning [3]."),              # oförändrad
        must("Nytt fynd utan citat."),
        must("Helt annat ämne om Brasilien.", "Motbild", previous="K1"),  # kapat nummer
        must(previous="K7", quote="| P1 | Gammal rad |"),
        must(quote="ny"),                                               # för kort citat
    ]
    out, degraded = lock.enforce(reqs, base)
    assert [r["level"] for r in out] == ["MÅSTE"] * 3 + ["BÖR"] * 5 and degraded == 5
    assert out[3]["text"].startswith(lock.DEGRADED_NOTE)


def test_changed_register_row_counts_as_changed(tmp_path):
    base = two_versions(tmp_path, [], claims_new=[
        {"id": "P1", "claim": "Studien omfattar artiklarna", "status": "belagt", "quote": "coded 272 items"}])
    out, _ = lock.enforce([must(quote="Studien omfattar artiklarna")], base)
    assert out[0]["level"] == "MÅSTE"


def test_failed_review_is_no_baseline(tmp_path):
    assert two_versions(tmp_path, [], verdict="FAIL") is None


def test_review_degrades_to_pass_and_archives_on_rereview(tw_run_dir):
    import test_research_s3s4 as s3
    run_dir = s3.reviewed_run_dir(tw_run_dir)
    first = reviewer.review(run_dir, tw.protocol(), 1, 1, 2, runner=tw.FakeRunner(
        review_json("REVISE", [MUST_REQ])), embed_fn=None)
    assert first.verdict == "REVISE" and first.locked_to is None
    runner = tw.FakeRunner(review_json("REVISE", [must("Nytt fynd.", "Motbild")]))
    second = reviewer.review(run_dir, tw.protocol(), 1, 2, 2, runner=runner, embed_fn=None)
    assert second.verdict == "PASS" and not second.must and second.degraded == 1 and second.locked_to == 1
    prompt = runner.calls[0]["prompt"]
    assert "## Låsta krav" in prompt and "- K1 [punkt 1] P2: Citatet stöder inte" in prompt
    assert (run_dir / "03_review_v1_fore1.json").exists() and (run_dir / "03_review_v1_fore1.md").exists()
    assert "nedgraderade till BÖR" in (run_dir / "03_review_v1.md").read_text(encoding="utf-8")


def test_review_model_from_environment(tw_run_dir, monkeypatch):
    import test_research_s3s4 as s3
    run_dir = s3.reviewed_run_dir(tw_run_dir)
    runner = tw.FakeRunner(review_json())
    monkeypatch.setenv("CLIO_RESEARCH_REVIEW_MODEL", "claude-sonnet-4-6")
    reviewer.review(run_dir, tw.protocol(), 1, 1, 2, runner=runner, embed_fn=None)
    assert runner.calls[0]["model"] == "claude-sonnet-4-6"


# ── --resume --force ──────────────────────────────────────────────────────────

OPEN = dict(MUST_REQ, previous="K1")


def _stuck(env):
    state, run_dir, protocol = start(env, "standard")
    runner = Runner(analyst=[tw.response(), tw.response()],
                    reviewer=[review_json("REVISE", [MUST_REQ]), review_json("REVISE", [OPEN])])
    state = main.run_pipeline(state, run_dir, protocol, flow_steps(runner, Notes()))
    assert state.status == "needs_human" and state.draft_version == 2
    return state, run_dir


def _force(state, run_dir, runner):
    code = main.cmd_resume(state.run_id, force=True, steps=flow_steps(runner, Notes()))
    return code, rs.load_state(run_dir)


def test_force_gives_one_review_one_revision_and_verification(env):
    state, run_dir = _stuck(env)
    runner = Runner(analyst=[tw.response()],
                    reviewer=[review_json("REVISE", [OPEN]), review_json("PASS")])
    code, state = _force(state, run_dir, runner)
    assert code == 0 and state.draft_version == 3 and state.review_round == 2 and not state.forced
    assert [r for r, _ in runner.calls] == ["reviewer", "analyst", "reviewer"]


def test_force_stops_after_one_revision(env):
    state, run_dir = _stuck(env)
    runner = Runner(analyst=[tw.response()], reviewer=[review_json("REVISE", [OPEN])] * 2)
    code, state = _force(state, run_dir, runner)
    assert code == 4 and state.draft_version == 3
    assert [r for r, _ in runner.calls] == ["reviewer", "analyst", "reviewer"]


def test_force_new_finding_in_unchanged_text_delivers(env):
    state, run_dir = _stuck(env)
    runner = Runner(reviewer=[review_json("REVISE", [must("Nytt fynd.", "Motbild")])])
    code, state = _force(state, run_dir, runner)
    assert code == 0 and state.draft_version == 2


def test_force_after_manual_draft_revises_without_model_response(env):
    state, run_dir = _stuck(env)
    manual = run_dir.parent / "v3.md"
    manual.write_text((run_dir / "02_draft_v2.md").read_text(encoding="utf-8"), encoding="utf-8")
    runner = Runner(reviewer=[review_json("REVISE", [OPEN])])
    assert main.cmd_resume(state.run_id, force=True, steps=flow_steps(runner, Notes()),
                           manual_draft=str(manual)) == 4                # ingen revision här
    assert not (run_dir / "02_response_v3.txt").exists()
    runner = Runner(analyst=[tw.response()], reviewer=[review_json("REVISE", [OPEN]), review_json("PASS")])
    code, state = _force(rs.load_state(run_dir), run_dir, runner)
    assert code == 0 and state.draft_version == 4
    final = (run_dir / "final.md").read_text(encoding="utf-8")
    assert "version 4 är en automatisk revision av den" in final and final.count("## Metod") == 1


# ── R15 och paused_auth ───────────────────────────────────────────────────────

def test_r15_ignores_source_titles_in_data_rows():
    table = ("| Nr | Titel | Skäl |\n|---|---|---|\n"
             "| 44 | Ställningstaganden och förslag till lösningar | Bortfiltrerad. |")
    assert "R15" not in rules(lint(good_report(extra_body=table), has_hypothesis=False))


def test_r15_still_hits_header_and_stance_value():
    for table in ("| Källa | Källans ställningstagande |\n|:--|--:|\n| [3] | x |",
                  "| Källa | Not |\n|---|---|\n| [3] | Ställningstagande: avvisar |"):
        assert "R15" in rules(lint(good_report(extra_body=table), has_hypothesis=False))


def test_revoked_oauth_token_is_auth_pause():
    for text in ("Failed to authenticate: OAuth token revoked. Please log in again or contact your "
                 "administrator.", "OAuth token has been revoked", "Your refresh token was revoked"):
        r = cr.parse_output(json.dumps({"is_error": True, "subtype": "success", "result": text}), 1)
        assert r.status == cr.STATUS_LIMIT and r.message.startswith(cr.AUTH_PREFIX), text
