"""
Tester för clio-versionwatch. Ingen server, inget nätverk, inget Claude-anrop.

Kör:  python -m pytest clio-versionwatch/tests -v
"""

from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import assess  # noqa: E402
import checker  # noqa: E402
import extras  # noqa: E402
import probes  # noqa: E402
import report  # noqa: E402
import state as state_mod  # noqa: E402
import upstream  # noqa: E402
import vwatch  # noqa: E402
from versions import (  # noqa: E402
    Finding,
    Reading,
    Release,
    Upstream,
    compare,
    expand_cycle,
    is_stable_tag,
    parse_date,
    parse_version,
)

TODAY = date(2026, 12, 22)
NOW = datetime(2026, 12, 22, 6, 30)


# ── versions ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text,expected", [
    ("v1.12.37", (1, 12, 37)), ("5.26.34", (5, 26, 34)), ("ollama version is 0.33.1", (0, 33, 1)),
    ("16.0.4335.5 CU28+GDR", (16, 0, 4335, 5)), ("19.0-20261123", (19, 0)), ("ingen", None), ("", None), (None, None),
])
def test_parse_version(text, expected):
    assert parse_version(text) == expected


@pytest.mark.parametrize("running,latest,expected", [
    ((1, 20, 2), (1, 20, 2), "current"), ((1, 20, 2), (1, 20, 3), "patch"), ((1, 20, 2), (1, 21, 0), "minor"),
    ((1, 20, 2), (2, 0, 0), "major"), ((1, 20, 2), (1, 20, 1), "ahead"), ((9, 1), (9, 1, 1), "patch"),
    ((15, 20), (15, 21), "minor"), ((5, 26, 34), (2026, 11, 0), "major"),
])
def test_compare(running, latest, expected):
    assert compare(running, latest) == expected


def test_stable_tag():
    assert is_stable_tag("v1.2.3") and is_stable_tag("5.26.1")
    assert not is_stable_tag("v1.2.3-rc1") and not is_stable_tag("9.2.0-develop") and not is_stable_tag("nightly")


def test_expand_cycle():
    assert expand_cycle("{major}", (15, 20)) == "15"
    assert expand_cycle("{major_minor}", (5, 26, 34)) == "5.26"
    assert expand_cycle("{major_minor}", (9,)) == "9.0"


def test_parse_date():
    assert parse_date("2026-11-23") == date(2026, 11, 23)
    assert parse_date("20261123") == date(2026, 11, 23)
    assert parse_date("2026-11-23T10:00:00Z") == date(2026, 11, 23)
    assert parse_date("nonsense") is None and parse_date(False) is None


# ── probes ──────────────────────────────────────────────────────────────────

def test_probe_docker_exec_with_build_group():
    spec = {"type": "docker_exec", "container": "x", "cmd": "odoo --version",
            "regex": r"Odoo Server (?P<version>\d+\.\d+)-(?P<build>\d{8})"}
    reading = probes.read_version(spec, run=lambda argv: "Odoo Server 19.0-20261123\n")
    assert reading.version == "19.0" and reading.build_date == date(2026, 11, 23)


def test_probe_docker_label_missing():
    with pytest.raises(probes.ProbeError):
        probes.read_version({"type": "docker_label", "container": "c"}, run=lambda argv: "<no value>\n")


def test_probe_docker_label_with_regex():
    reading = probes.read_version({"type": "docker_label", "container": "c", "regex": r"(\d+\.\d+\.\d+)"},
                                  run=lambda argv: "v1.12.37\n")
    assert reading.version == "1.12.37"


def test_probe_http_json_and_host():
    seen = []

    def fake_http(url):
        seen.append(url)
        return json.dumps({"version": "9.1", "x": 1})

    spec = {"type": "http", "url": "http://{host}:3000/api/info", "json": "version"}
    assert probes.read_version(spec, host="10.0.0.1", http=fake_http).version == "9.1"
    assert seen == ["http://10.0.0.1:3000/api/info"]


def test_probe_regex_mismatch_and_unknown_type():
    with pytest.raises(probes.ProbeError):
        probes.read_version({"type": "cmd", "cmd": "x", "regex": r"v(\d+)"}, run=lambda argv: "nope")
    with pytest.raises(probes.ProbeError):
        probes.read_version({"type": "magic"})


# ── upstream ────────────────────────────────────────────────────────────────

def test_github_release_filters_prereleases_and_unstable_tags():
    data = [
        {"tag_name": "v1.21.0", "published_at": "2026-12-01T00:00:00Z", "body": "notes", "html_url": "u"},
        {"tag_name": "v1.22.0-rc1", "prerelease": False},
        {"tag_name": "v1.22.0", "prerelease": True},
        {"tag_name": "v1.23.0", "draft": True},
    ]
    up = upstream.fetch_upstream({"type": "github_release", "repo": "a/b"}, http_get=lambda url: data)
    assert [r.version for r in up.releases] == ["v1.21.0"] and up.releases[0].date == "2026-12-01"


def test_github_tags_only_stable():
    data = [{"name": "5.26.35"}, {"name": "5.26.35-rc1"}, {"name": "latest"}]
    up = upstream.fetch_upstream({"type": "github_tags", "repo": "a/b"}, http_get=lambda url: data)
    assert [r.version for r in up.releases] == ["5.26.35"]


def test_github_404_is_error():
    with pytest.raises(upstream.UpstreamError):
        upstream.fetch_upstream({"type": "github_release", "repo": "a/b"}, http_get=lambda url: None)


EOL_PG = [
    {"cycle": "19", "latest": "19.0", "latestReleaseDate": "2026-11-16", "releaseDate": "2026-11-19", "eol": "2031-11-19"},
    {"cycle": "15", "latest": "15.21", "latestReleaseDate": "2026-12-10", "releaseDate": "2022-10-13", "eol": "2027-11-11"},
    {"cycle": "14", "latest": "14.25", "latestReleaseDate": "2026-12-10", "releaseDate": "2021-09-30", "eol": "2026-11-12"},
]


def test_endoflife_cycle_eol_and_newer_majors():
    spec = {"type": "endoflife", "product": "postgresql", "cycle": "{major}"}
    up = upstream.fetch_upstream(spec, running=(15, 20), http_get=lambda url: EOL_PG)
    assert up.eol == date(2027, 11, 11)
    assert sorted(r.version for r in up.releases) == ["15.21", "19.0"]


def test_endoflife_missing_cycle_is_error():
    spec = {"type": "endoflife", "product": "postgresql", "cycle": "{major}"}
    with pytest.raises(upstream.UpstreamError):
        upstream.fetch_upstream(spec, running=(7, 1), http_get=lambda url: EOL_PG)


def test_github_branch_with_next_branch():
    def fake(url):
        if "/commits/" in url:
            return {"commit": {"committer": {"date": "2026-12-20T10:00:00Z"}}}
        return {"name": "20.0"} if url.endswith("/branches/20.0") else None

    spec = {"type": "github_branch", "repo": "odoo/odoo", "branch": "19.0", "next_branch": "20.0"}
    up = upstream.fetch_upstream(spec, http_get=fake)
    assert up.branch_date == date(2026, 12, 20) and up.next_branch_exists


# ── checker ─────────────────────────────────────────────────────────────────

def _up(*versions, eol=None, **kw):
    return Upstream(releases=[Release(v, "2026-12-01", f"notes {v}", f"https://x/{v}") for v in versions], eol=eol, **kw)


def test_update_in_same_major_and_separate_major():
    findings = checker.evaluate("Qdrant", Reading("1.20.2"), _up("v1.20.2", "v1.21.0", "v2.0.0"), TODAY)
    kinds = {f.kind: f for f in findings}
    assert kinds["update"].latest == "v1.21.0" and kinds["update"].bump == "minor"
    assert kinds["update"].key == "update:Qdrant:v1.21.0"
    assert kinds["major"].latest == "v2.0.0" and kinds["major"].remind_days == 30


def test_up_to_date_gives_nothing():
    assert checker.evaluate("Qdrant", Reading("1.20.2"), _up("v1.20.2", "v1.19.0"), TODAY) == []


def test_running_ahead_gives_nothing():
    assert checker.evaluate("X", Reading("2.0.0"), _up("1.9.0"), TODAY) == []


def test_notes_cover_only_versions_between_running_and_latest():
    findings = checker.evaluate("Q", Reading("1.20.0"), _up("v1.19.0", "v1.20.1", "v1.20.2", "v2.0.0"), TODAY)
    update = next(f for f in findings if f.kind == "update")
    assert "notes v1.20.1" in update.notes and "notes v1.20.2" in update.notes
    assert "notes v1.19.0" not in update.notes and "notes v2.0.0" not in update.notes


def test_eol_warning_window():
    soon = checker.evaluate("PG", Reading("15.20"), _up("15.20", eol=TODAY + timedelta(days=100)), TODAY)
    assert [f.kind for f in soon] == ["eol"] and "om 100 dagar" in soon[0].title
    past = checker.evaluate("PG", Reading("15.20"), _up("15.20", eol=TODAY - timedelta(days=5)), TODAY)
    assert "har passerat" in past[0].title
    far = checker.evaluate("PG", Reading("15.20"), _up("15.20", eol=TODAY + timedelta(days=900)), TODAY)
    assert far == []


def test_stale_rolling_release_and_next_branch():
    reading = Reading("19.0", build_date=date(2026, 10, 1))
    up = Upstream(branch_date=date(2026, 12, 20), next_branch_exists=True)
    kinds = {f.kind for f in checker.evaluate("Odoo", reading, up, TODAY, max_age_days=60)}
    assert kinds == {"stale", "next_branch"}
    fresh = Reading("19.0", build_date=date(2026, 12, 1))
    kinds = {f.kind for f in checker.evaluate("Odoo", fresh, Upstream(branch_date=date(2026, 12, 20)), TODAY, max_age_days=60)}
    assert kinds == set()


def test_unparseable_version_is_probe_error():
    assert checker.evaluate("X", Reading("???"), _up("1.0"), TODAY)[0].kind == "probe_error"


# ── state ───────────────────────────────────────────────────────────────────

def test_state_due_and_reminder():
    state = {"reported": {}}
    assert state_mod.is_due(state, "k", 7, NOW)
    state_mod.mark_reported(state, ["k"], NOW)
    assert not state_mod.is_due(state, "k", 7, NOW + timedelta(days=3))
    assert state_mod.is_due(state, "k", 7, NOW + timedelta(days=7))


def test_state_prune_resets_resolved_findings():
    state = {"reported": {}}
    state_mod.mark_reported(state, ["update:a:1", "update:b:2"], NOW)
    state_mod.prune(state, {"update:a:1"}, NOW)
    assert list(state["reported"]) == ["update:a:1"]


def test_state_prune_keeps_recent_pip_keys():
    state = {"reported": {}}
    state_mod.mark_reported(state, ["pip:env:2026-W52"], NOW)
    state_mod.prune(state, set(), NOW + timedelta(days=2))
    assert "pip:env:2026-W52" in state["reported"]
    state_mod.prune(state, set(), NOW + timedelta(days=40))
    assert "pip:env:2026-W52" not in state["reported"]


def test_state_roundtrip(tmp_path):
    path = tmp_path / "s.json"
    state_mod.save({"reported": {"k": "2026-12-22T06:30:00"}}, path)
    assert state_mod.load(path)["reported"]["k"].startswith("2026-12-22")
    assert state_mod.load(tmp_path / "missing.json") == {"reported": {}}


def test_failure_counter_resets_on_success():
    state = {}
    assert state_mod.bump_failures(state, {"a"}) == {"a": 1}
    assert state_mod.bump_failures(state, {"a"}) == {"a": 2}
    assert state_mod.bump_failures(state, set()) == {}


# ── assess ──────────────────────────────────────────────────────────────────

class _Result:
    def __init__(self, status="ok", text="", message=""):
        self.status, self.text, self.message = status, text, message

    @property
    def is_ok(self):
        return self.status == "ok"


def _finding(key="update:Q:v1.21.0", kind="update"):
    return Finding(kind, "Q", key, "Q: 1.20.2 → v1.21.0", running="1.20.2", latest="v1.21.0", bump="minor",
                   notes="fixar", context="RAG")


def test_parse_response_tolerates_surrounding_text():
    text = 'Här:\n[{"key":"k","urgency":"hög","summary":"s","action":"a"},{"key":"x","urgency":"okänd"}]\n📊 Tokens'
    parsed = assess.parse_response(text)
    assert list(parsed) == ["k"] and parsed["k"].urgency == "hög"


def test_parse_response_rejects_garbage():
    with pytest.raises(ValueError):
        assess.parse_response("inget json")


def test_assess_success(tmp_path):
    captured = {}

    def runner(role, prompt, model, workdir, system_prompt=None, timeout_s=0):
        captured.update(role=role, prompt=prompt, system=system_prompt)
        return _Result(text='[{"key":"update:Q:v1.21.0","urgency":"medel","summary":"s","action":"a"}]')

    result, error = assess.assess([_finding(), _finding("eol:x", "eol")], runner=runner, workdir=tmp_path)
    assert error == "" and result["update:Q:v1.21.0"].urgency == "medel"
    assert captured["role"] == "analyst" and "eol:x" not in captured["prompt"]   # bara update/major skickas
    assert "EXTERN TEXT" in captured["system"]


def test_assess_limit_or_exception_never_raises(tmp_path):
    result, error = assess.assess([_finding()], runner=lambda *a, **k: _Result("limit", message="usage limit"),
                                  workdir=tmp_path)
    assert result == {} and "limit" in error

    def boom(*a, **k):
        raise RuntimeError("kaboom")

    result, error = assess.assess([_finding()], runner=boom, workdir=tmp_path)
    assert result == {} and "kaboom" in error


def test_assess_nothing_to_do():
    assert assess.assess([_finding("eol:x", "eol")], runner=lambda *a, **k: 1 / 0) == ({}, "")


# ── report ──────────────────────────────────────────────────────────────────

def test_report_contains_assessment_and_overview():
    findings = [_finding()]
    assessments = {"update:Q:v1.21.0": assess.Assessment("hög", "Säkerhetsfix.", "Uppdatera i kväll.")}
    assert report.subject(TODAY, findings, assessments) == "Versionsbevakning 2026-12-22: 1 nytt, högsta brådska: hög"
    body = report.build_body(TODAY, findings, assessments, ["  Qdrant   1.20.2   uppdatering"])
    assert "NYA RELEASER" in body and "Brådska: hög. Säkerhetsfix." in body and "Åtgärd: Uppdatera i kväll." in body
    assert "ÖVERSIKT" in body and "Qdrant   1.20.2" in body


def test_report_notes_missing_assessment():
    body = report.build_body(TODAY, [_finding()], {}, [], assess_error="limit: usage limit")
    assert "Claude-bedömningen saknas" in body


# ── extras ──────────────────────────────────────────────────────────────────

def test_git_behind():
    def run(argv, timeout=30):
        if "rev-list" in argv:
            return "3\n"
        if "rev-parse" in argv:
            return "abc1234\n"
        return ""

    found = extras.git_behind("repo", "/p", "19.0", run=run)
    assert found[0].kind == "git_behind" and found[0].key == "git_behind:repo:abc1234" and "3 commit" in found[0].title
    assert extras.git_behind("repo", "/p", "19.0", run=lambda argv, timeout=30: "0\n") == []


def test_git_error_becomes_finding():
    def run(argv, timeout=30):
        raise probes.ProbeError("nät nere")

    assert extras.git_behind("repo", "/p", "19.0", run=run)[0].kind == "probe_error"


def test_pip_outdated_only_major_lags():
    data = [{"name": "pydantic", "version": "1.10.0", "latest_version": "2.5.0"},
            {"name": "requests", "version": "2.31.0", "latest_version": "2.32.0"}]
    found = extras.pip_outdated("venv", "/py", TODAY, run=lambda argv, timeout=30: json.dumps(data))
    assert len(found) == 1 and "pydantic 1.10.0 → 2.5.0" in found[0].detail and "requests" not in found[0].detail
    assert found[0].key == "pip:venv:2026-W52"
    assert extras.pip_outdated("venv", "/py", TODAY, run=lambda argv, timeout=30: "[]") == []


# ── hela flödet (collect + select_due) ──────────────────────────────────────

REGISTRY = {
    "host": "h",
    "services": [
        {"name": "Qdrant", "probe": {"type": "http"}, "upstream": {"type": "github_release", "repo": "q/q"},
         "context": "RAG"},
        {"name": "Trasig", "probe": {"type": "http"}, "upstream": {"type": "github_release", "repo": "t/t"}},
    ],
    "git_repos": [{"name": "repo", "path": "/p", "branch": "19.0"}],
}


def _read(spec, host=""):
    raise probes.ProbeError("nere")


def test_collect_end_to_end():
    def read(spec, host=""):
        if spec is REGISTRY["services"][1]["probe"]:
            raise probes.ProbeError("container nere")
        return Reading("1.20.2")

    def fetch(spec, running=None):
        return _up("v1.20.2", "v1.21.0")

    findings, overview = vwatch.collect(REGISTRY, TODAY, read=read, fetch=fetch,
                                        git_check=lambda n, p, b: [])
    assert {f.kind for f in findings} == {"update", "probe_error"}
    assert any("Qdrant" in line and "uppdatering finns" in line for line in overview)
    assert any("Trasig" in line and "FEL" in line for line in overview)
    assert any("i fas med origin" in line for line in overview)


def test_same_new_major_is_merged_across_services():
    services = [{"name": n, "probe": {"type": "x"}, "upstream": {"type": "endoflife", "product": "postgresql"}}
                for n in ("PG1", "PG2", "PG3")]
    findings, _ = vwatch.collect({"services": services}, TODAY, read=lambda spec, host="": Reading("15.20"),
                                 fetch=lambda spec, running=None: _up("15.20", "19.0"))
    majors = [f for f in findings if f.kind == "major"]
    assert len(majors) == 1 and majors[0].key == "major:postgresql:19.0"
    assert "gäller även: PG2 (15.20), PG3 (15.20)" in majors[0].title


def test_upstream_failure_is_reported_as_error_not_crash():
    def fetch(spec, running=None):
        raise upstream.UpstreamError("GitHub nere")

    findings, _ = vwatch.collect({"services": REGISTRY["services"][:1]}, TODAY,
                                 read=lambda spec, host="": Reading("1.0"), fetch=fetch)
    assert findings[0].key == "upstream_error:Qdrant"


def test_upstream_is_fetched_once_per_spec():
    calls = []

    def fetch(spec, running=None):
        calls.append(spec)
        return _up("15.20")

    services = [{"name": n, "probe": {"type": "x"}, "upstream": {"type": "endoflife", "product": "postgresql"}}
                for n in ("PG1", "PG2")]
    vwatch.collect({"services": services}, TODAY, read=lambda spec, host="": Reading("15.20"), fetch=fetch)
    assert len(calls) == 1


def test_only_filter_skips_extras():
    findings, overview = vwatch.collect(REGISTRY, TODAY, only="qdrant", read=lambda spec, host="": Reading("1.0"),
                                        fetch=lambda spec, running=None: _up("1.0"),
                                        git_check=lambda n, p, b: 1 / 0)
    assert len(overview) == 1


def test_select_due_dedups_and_delays_errors():
    update = _finding()
    error = Finding("probe_error", "Y", "probe_error:Y", "Y: nere")
    state = {"reported": {}}

    first = vwatch.select_due([update, error], state, NOW, force=False)
    assert first == [update]                                   # felet väntar tills det upprepats
    state_mod.mark_reported(state, [update.key], NOW)

    second = vwatch.select_due([update, error], state, NOW + timedelta(days=1), force=False)
    assert second == [error]                                   # uppdateringen är redan rapporterad

    forced = vwatch.select_due([update, error], state, NOW + timedelta(days=1), force=True)
    assert len(forced) == 2


def test_pip_check_skipped_when_done_this_week():
    registry = {"python_envs": [{"name": "env", "python": "/py"}]}
    state = {"reported": {}}
    calls = []

    def pip(name, python, today):
        calls.append(name)
        return []

    vwatch.collect(registry, TODAY, state=state, now=NOW, pip_check=pip)
    vwatch.collect(registry, TODAY, state=state, now=NOW + timedelta(hours=2), pip_check=pip)
    assert calls == ["env"]                                    # andra körningen hoppar över pip


def test_registry_file_is_valid():
    import yaml
    registry = yaml.safe_load((Path(__file__).resolve().parent.parent / "registry.yaml").read_text(encoding="utf-8"))
    probe_types = {"docker_exec", "docker_label", "http", "cmd"}
    up_types = {"github_release", "github_tags", "endoflife", "github_branch"}
    names = [s["name"] for s in registry["services"]]
    assert len(names) == len(set(names)) and len(names) >= 10
    for svc in registry["services"]:
        assert svc["probe"]["type"] in probe_types, svc["name"]
        assert svc["upstream"]["type"] in up_types, svc["name"]
        if svc["upstream"]["type"] in ("github_release", "github_tags", "github_branch"):
            assert "/" in svc["upstream"]["repo"]
