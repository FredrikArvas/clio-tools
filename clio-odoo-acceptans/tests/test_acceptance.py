"""
pytest-tester för clio-odoo-acceptans. Rör aldrig docker eller riktiga databaser.
"""

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import make_acceptance as acc
import sanitize as san


KEEP = ("boss@example.test",)


# ── Regler för undantag och namn ───────────────────────────────────────────────

@pytest.mark.parametrize("login", ["admin", "Boss@Example.test", "svc-uap-harvest", "svc_x"])
def test_kept_logins(login):
    assert san.is_kept(login, KEEP)
    assert san.is_kept("clio-bot@example.com", KEEP)


@pytest.mark.parametrize("login", ["clio@arvas.international", "clio-bot2@x.se", "admin2", "portal@x.se", ""])
def test_scrambled_logins(login):
    assert not san.is_kept(login, KEEP)


def test_target_name_adds_suffix():
    assert acc.target_name("aiab") == "aiab_acc"
    assert acc.target_name("gsf", "_t1") == "gsf_t1"
    for source, suffix in (("gsf_t1", "_acc"), ("gsf", ""), ("gsf", "_prod")):
        try:
            acc.target_name(source, suffix)
        except acc.AcceptanceError:
            continue
        raise AssertionError((source, suffix))


@pytest.mark.parametrize("name", ["aiab_acc", "a; DROP", "../etc", "-x", ""])
def test_target_name_refuses(name):
    with pytest.raises(acc.AcceptanceError):
        acc.target_name(name)


# ── sanitize ───────────────────────────────────────────────────────────────────

class FakeCursor:
    def __init__(self, users, dbname="aiab_acc", active_crons=0):
        self.users, self.dbname, self.active_crons = users, dbname, active_crons
        self.queries, self.result = [], []
        self.commit, self.rollback = MagicMock(), MagicMock()

    def execute(self, query, params=()):
        self.queries.append((query, params))
        if query.startswith("SELECT id, login"):
            self.result = self.users
        elif "information_schema" in query:
            self.result = [(1,)]
        elif "FROM ir_cron" in query:
            self.result = [(self.active_crons,)]
        elif "count(*)" in query:
            self.result = [(0,)]
        elif "database.is_neutralized" in query:
            self.result = [("true",)]
        else:
            self.result = []

    def fetchall(self):
        return self.result


def make_env(cursor):
    users_model, params_model = MagicMock(), MagicMock()
    env = MagicMock()
    env.cr = cursor
    env.__getitem__.side_effect = {
        "res.users": users_model, "ir.config_parameter": params_model,
    }.__getitem__
    return env, users_model, params_model.sudo.return_value


USERS = [(2, "admin", True), (7, "anna@x.se", True), (8, "svc-obit", True), (9, "bo@x.se", False)]


def test_sanitize_changes_only_other_users_and_commits():
    cursor = FakeCursor(USERS)
    env, users_model, params = make_env(cursor)
    result = san.sanitize(env, KEEP, "https://acc.example.test")

    changed = [c.args[0] for c in users_model._set_encrypted_password.call_args_list]
    assert changed == [7, 9]
    assert result["kept"] == ["admin", "svc-obit"]
    assert result["scrambled"] == 2
    assert result["problems"] == []
    deletes = [p for q, p in cursor.queries if q.startswith("DELETE FROM res_users_apikeys")]
    assert deletes == [((7, 9),)]
    written = [c.args[0] for c in params.set_param.call_args_list]
    assert {"database.secret", "database.uuid", "web.base.url"} <= set(written)
    cursor.commit.assert_called_once()


def test_sanitize_rolls_back_when_cron_is_still_active():
    cursor = FakeCursor(USERS, active_crons=3)
    env, _, _ = make_env(cursor)
    result = san.sanitize(env, KEEP)
    assert result["problems"] == ["3 cron-jobb är aktiva"]
    cursor.commit.assert_not_called()
    cursor.rollback.assert_called_once()


def test_sanitize_refuses_other_database():
    env, users_model, _ = make_env(FakeCursor(USERS, dbname="aiab"))
    with pytest.raises(RuntimeError, match="vägrar"):
        san.sanitize(env, KEEP)
    users_model._set_encrypted_password.assert_not_called()


def test_sanitize_requires_an_active_login_you_can_use():
    env, _, _ = make_env(FakeCursor([(7, "anna@x.se", True), (8, "svc-obit", True)]))
    with pytest.raises(RuntimeError, match="inget aktivt personkonto"):
        san.sanitize(env, KEEP)


def test_shell_source_runs_like_odoo_shell(capsys):
    """make_acceptance skickar filen som källkod; den måste gå att exec:a."""
    env, _, _ = make_env(FakeCursor(USERS))
    code = acc.SANITIZE_FILE.read_text(encoding="utf-8") + "\nrun_in_shell(env, (), '')\n"
    exec(code, {"env": env})
    line = capsys.readouterr().out.strip()
    assert json.loads(line[len(san.RESULT_PREFIX):])["problems"] == []


# ── Orkestrering ───────────────────────────────────────────────────────────────

PLAN = {
    "source": "aiab", "target": "aiab_acc", "user": "odoo",
    "collate": "C", "ctype": "C", "target_exists": False,
}
STEPS = ("create_hidden_database", "copy_database", "copy_filestore", "neutralize")


def patched_build(sanitize_result):
    calls = []
    fakes = {name: (lambda plan, n=name: calls.append(n)) for name in STEPS}
    fakes["sanitize_in_odoo"] = lambda plan, keep, url: calls.append("sanitize") or sanitize_result
    fakes["publish"] = lambda plan: calls.append("publish")
    return calls, patch.multiple(acc, **fakes)


def test_build_publishes_last():
    calls, patches = patched_build({"problems": []})
    with patches:
        acc.build(PLAN, KEEP, "")
    assert calls == [*STEPS, "sanitize", "publish"]


def test_build_keeps_database_hidden_on_problem():
    calls, patches = patched_build({"problems": ["1 cron-jobb är aktiva"]})
    with patches, pytest.raises(acc.AcceptanceError):
        acc.build(PLAN, KEEP, "")
    assert "publish" not in calls


def test_database_is_created_with_hold_role_as_owner():
    with patch.object(acc, "_psql") as psql:
        acc.create_hidden_database(PLAN)
    statements = [c.args[1] for c in psql.call_args_list]
    assert any(f"OWNER {acc.HOLD_ROLE}" in s for s in statements)
    assert not any("DROP DATABASE" in s for s in statements)


@pytest.mark.parametrize("flags,exists", [([], False), (["--run"], True)])
def test_main_does_not_build(flags, exists):
    plan = {**PLAN, "target_exists": exists}
    with patch.object(acc, "preflight", return_value=plan), \
            patch.object(acc, "load_keep_logins", return_value=KEEP), \
            patch.object(acc, "describe_users", return_value=(["admin"], 4)), \
            patch.object(acc, "build") as build:
        code = acc.main(["--db", "aiab", *flags])
    build.assert_not_called()
    assert code == (1 if exists else 0)


def test_run_raises_on_failed_command():
    failed = MagicMock(returncode=1, stdout="", stderr="brus\npsql: error: nej")
    with patch.object(acc.subprocess, "run", return_value=failed):
        with pytest.raises(acc.AcceptanceError, match="nej"):
            acc._run(["docker", "exec", "x"])


def test_keep_logins_come_from_the_environment(monkeypatch):
    monkeypatch.setenv(acc.KEEP_VARIABLE, " a@example.test, b@example.test ")
    assert acc.load_keep_logins() == ("a@example.test", "b@example.test")


def test_missing_keep_logins_stops_the_run(monkeypatch, tmp_path):
    monkeypatch.delenv(acc.KEEP_VARIABLE, raising=False)
    monkeypatch.setattr(acc, "ENV_FILE", tmp_path / "saknas")
    with pytest.raises(acc.AcceptanceError, match=acc.KEEP_VARIABLE):
        acc.load_keep_logins()


def test_unmatched_logins_are_reported():
    assert acc.unmatched_logins(("Boss@example.test", "typo"), ["admin", "boss@example.test"]) == ["typo"]
