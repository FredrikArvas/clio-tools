"""Tester för laddningen av testdata. Ingen Docker behövs."""

import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import load_test_data as loader  # noqa: E402

acceptance = loader.acceptance


def _plan(**extra):
    return {"name": "kund", "target": "kund_t0", "user": "odoo", "exists": False, **extra}


def test_latest_dump_picks_newest_date(tmp_path):
    for date in ("2026-01-02", "2026-01-10"):
        (tmp_path / "postgres" / date).mkdir(parents=True)
        (tmp_path / "postgres" / date / "kund.sql.gz").write_bytes(b"")
    assert loader.latest_dump("kund", tmp_path).parent.name == "2026-01-10"


def test_missing_dump_is_an_error(tmp_path):
    with pytest.raises(loader.LoadError):
        loader.latest_dump("kund", tmp_path)


def test_hidden_name_is_accepted_by_sanitize():
    from sanitize import TARGET_PATTERN

    assert re.search(TARGET_PATTERN, "kund" + loader.HIDDEN_SUFFIX)


def test_refuses_containers_outside_the_test_project(monkeypatch):
    monkeypatch.setattr(acceptance, "_run", lambda *args, **kwargs: "odoo19\n")
    before = acceptance.DB_CONTAINER
    with pytest.raises(loader.LoadError):
        loader.use_test_containers()
    assert acceptance.DB_CONTAINER == before


def _record_steps(monkeypatch, problems):
    calls = []
    for module, name in ((acceptance, "create_hidden_database"), (loader, "restore_database"),
                         (loader, "copy_filestore"), (acceptance, "neutralize"),
                         (loader, "clear_secrets"), (loader, "upgrade_outdated"),
                         (loader, "set_graph_password"),
                         (loader, "publish_as")):
        monkeypatch.setattr(module, name, lambda plan, _name=name: calls.append(_name))
    monkeypatch.setattr(acceptance, "sanitize_in_odoo", lambda *args: {"problems": problems})
    monkeypatch.setattr(loader, "missing_files", lambda plan: 0)
    return calls


def test_publishes_last_when_everything_is_verified(monkeypatch):
    calls = _record_steps(monkeypatch, [])
    loader.load(_plan(), ("admin",), "http://test")
    assert calls[-1] == "publish_as"
    assert calls.index("clear_secrets") > calls.index("neutralize")


def test_failed_verification_leaves_database_hidden(monkeypatch):
    calls = _record_steps(monkeypatch, ["cron är aktiv"])
    with pytest.raises(loader.LoadError):
        loader.load(_plan(), ("admin",), "http://test")
    assert "publish_as" not in calls


def test_nothing_is_loaded_without_isolation(monkeypatch):
    monkeypatch.setattr(loader, "_prepare", lambda args: (("admin",), [_plan()]))
    monkeypatch.setattr(loader.isolation, "check", lambda: 1)
    monkeypatch.setattr(loader, "load", lambda *args: pytest.fail("laddade utan isolering"))
    assert loader.main(["--db", "kund", "--run"]) == 1


def test_existing_database_needs_replace(monkeypatch):
    monkeypatch.setattr(loader, "_prepare", lambda args: (("admin",), [_plan(exists=True)]))
    monkeypatch.setattr(loader, "load", lambda *args: pytest.fail("ersatte utan --replace"))
    assert loader.main(["--db", "kund", "--run"]) == 1


def test_upgrade_runs_before_sanitizing(monkeypatch):
    calls = _record_steps(monkeypatch, [])
    monkeypatch.setattr(acceptance, "sanitize_in_odoo",
                        lambda *args: calls.append("sanitize") or {"problems": []})
    loader.load(_plan(), ("admin",), "http://test")
    assert calls.index("clear_secrets") < calls.index("upgrade_outdated") < calls.index("sanitize")


def _old_database(monkeypatch, code):
    rows = ["base|19.0.1.3", "recept|19.0.1.14.0", "borta|19.0.1.0"]
    monkeypatch.setattr(acceptance, "_psql", lambda *args: rows)
    monkeypatch.setattr(loader, "code_versions", lambda names: code)
    calls = []
    monkeypatch.setattr(acceptance, "neutralize", lambda plan: calls.append("neutralize"))
    monkeypatch.setattr(loader, "clear_secrets", lambda plan: calls.append("clear"))
    monkeypatch.setattr(loader.release, "upgrade",
                        lambda container, database, modules: calls.append((database, modules)))
    return calls


def test_only_changed_modules_are_upgraded_then_cleaned_again(monkeypatch):
    calls = _old_database(monkeypatch, {"base": "19.0.1.3", "recept": "19.0.1.18.0", "borta": None})
    loader.upgrade_outdated(_plan())
    assert calls == [("kund_t0", ["recept"]), "neutralize", "clear"]


def test_current_database_is_left_alone(monkeypatch):
    calls = _old_database(monkeypatch, {"base": "19.0.1.3", "recept": "19.0.1.14.0", "borta": "19.0.1.0"})
    loader.upgrade_outdated(_plan())
    assert calls == []


def test_failed_upgrade_leaves_database_hidden(monkeypatch):
    calls = _record_steps(monkeypatch, [])

    def fail(plan):
        raise loader.release.ReleaseError("trasig migrering")

    monkeypatch.setattr(loader, "upgrade_outdated", fail)
    monkeypatch.setattr(loader, "_prepare", lambda args: (("admin",), [_plan()]))
    monkeypatch.setattr(loader.isolation, "check", lambda: 0)
    monkeypatch.setattr(loader, "test_url", lambda: "http://test")
    assert loader.main(["--db", "kund", "--run"]) == 1
    assert "publish_as" not in calls


def test_filestore_follows_the_database_when_published(monkeypatch):
    commands = []
    monkeypatch.setattr(acceptance, "_run", lambda command, **kwargs: commands.append(command[3:]) or "")
    monkeypatch.setattr(acceptance, "_psql", lambda *args: [])
    loader.publish_as(_plan())
    root = acceptance.FILESTORE_ROOT
    assert commands == [["rm", "-rf", "--", f"{root}/kund"], ["mv", "--", f"{root}/kund_t0", f"{root}/kund"]]


class _Shell:
    def __init__(self, returncode, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


def _shell_returns(monkeypatch, shell):
    monkeypatch.setattr(acceptance.subprocess, "run", lambda *args, **kwargs: shell)


def test_shell_result_is_returned(monkeypatch):
    _shell_returns(monkeypatch, _Shell(0, acceptance.RESULT_PREFIX + '{"problems": []}\n'))
    assert acceptance.sanitize_in_odoo(_plan(), ("admin",), "") == {"problems": []}


def test_failed_shell_shows_the_whole_output(monkeypatch):
    error = "Traceback (most recent call last):\nUndefinedColumn: res_partner.token\n        ^"
    _shell_returns(monkeypatch, _Shell(1, stderr=error))
    with pytest.raises(loader.LoadError) as caught:
        acceptance.sanitize_in_odoo(_plan(), ("admin",), "")
    assert error in str(caught.value)
