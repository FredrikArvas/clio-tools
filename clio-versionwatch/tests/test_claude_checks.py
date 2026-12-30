"""Tester för claude_checks.py — inget riktigt Claude-anrop."""

from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import claude_checks  # noqa: E402
import ledger  # noqa: E402
from assess import _load_claude_runner  # noqa: E402
from report import severity  # noqa: E402

TODAY = date(2026, 12, 30)
RUNNER = _load_claude_runner()
REVOKED = "Failed to authenticate: OAuth token revoked. Please log in again or contact your administrator."


def fake_module(*answers: str):
    """run_claude som tolkar svaren med den riktiga parsern. Tom sträng = lyckat anrop."""
    queue = list(answers)

    def run_claude(role, prompt, model, workdir, **kwargs):
        error = queue.pop(0)
        out = json.dumps({"result": error or "OK", "is_error": bool(error)})
        return RUNNER.parse_output(out, 1 if error else 0, model)

    return SimpleNamespace(run_claude=run_claude, AUTH_PREFIX=RUNNER.AUTH_PREFIX)


def run(tmp_path, monkeypatch, *answers, token: str = ""):
    monkeypatch.setenv(claude_checks.TOKEN_ENV, token)
    return claude_checks.check(TODAY, module=fake_module(*answers), workdir=tmp_path)


def test_working_login_gives_no_finding(tmp_path, monkeypatch):
    findings, overview = run(tmp_path, monkeypatch, "")
    assert findings == [] and "fungerar" in overview[0]


def test_revoked_token_in_env_is_reported_even_if_login_works(tmp_path, monkeypatch):
    findings, overview = run(tmp_path, monkeypatch, REVOKED, "", token="t")
    assert [f.key for f in findings] == ["claude_auth:token i .env"]
    assert severity(findings[0], {}) == "hög" and "fungerar" not in overview[0]


def test_other_errors_do_not_alarm_or_close(tmp_path, monkeypatch):
    findings, overview = run(tmp_path, monkeypatch, "usage limit reached")
    assert findings == [] and "ej testad" in overview[0]
    assert "claude_auth" not in ledger.checked_scopes({}, [], overview, set(), [])


def test_item_is_closed_when_login_works_again(tmp_path, monkeypatch):
    book = {"items": {}, "runs": []}
    findings, overview = run(tmp_path, monkeypatch, REVOKED)
    ledger.update(book, findings, {}, TODAY, ledger.checked_scopes({}, findings, overview, set(), []), set())
    assert [i["status"] for i in book["items"].values()] == ["open"]
    findings, overview = run(tmp_path, monkeypatch, "")
    ledger.update(book, findings, {}, TODAY, ledger.checked_scopes({}, findings, overview, set(), []), set())
    assert [i["status"] for i in book["items"].values()] == ["resolved"]


def test_token_is_removed_for_the_login_path(monkeypatch):
    seen = {}
    monkeypatch.setattr(claude_checks.subprocess, "run", lambda command, **kw: seen.update(kw["env"]))
    claude_checks._without_token(["claude"], env={claude_checks.TOKEN_ENV: "t", "HOME": "/h"})
    assert seen == {"HOME": "/h"}
