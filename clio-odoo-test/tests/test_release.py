"""Tester för uppdatera, godkänn och driftsätt. Riktiga git-repon, ingen Docker."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import deploy  # noqa: E402
import release  # noqa: E402


def _git(path, *arguments):
    subprocess.run(["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@t", *arguments],
                   check=True, capture_output=True)


def _commit(path, name, text):
    target = path / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    _git(path, "add", "-A")
    _git(path, "commit", "-qm", name)
    return release.head(path)


@pytest.fixture
def repo(tmp_path):
    """Ett repo i prod och testets klon av det, med en modul."""
    prod, test = tmp_path / "prod", tmp_path / "addons" / "kund"
    prod.mkdir()
    _git(prod, "init", "-q", "-b", "19.0")
    _commit(prod, "modul/__manifest__.py", "{'version': '19.0.1.0'}")
    test.parent.mkdir()
    subprocess.run(["git", "clone", "-q", str(prod), str(test)], check=True, capture_output=True)
    return {"name": "kund", "prod": prod, "test": test, "mounts": [test], "plan": {"branch": "19.0"}}


def test_changed_module_is_found_and_other_files_ignored(repo):
    base = release.head(repo["test"])
    _commit(repo["test"], "modul/models/x.py", "x = 1")
    new = _commit(repo["test"], "README.md", "hej")
    assert release.changed_modules(repo, base, new) == ["modul"]


def test_modules_outside_the_mounted_folder_are_ignored(repo):
    base = release.head(repo["test"])
    new = _commit(repo["test"], "annan/__manifest__.py", "{}")
    repo["mounts"] = [repo["test"] / "modul"]
    assert release.changed_modules(repo, base, new) == []


def test_known_errors_do_not_stop_but_new_ones_do(monkeypatch, tmp_path):
    monkeypatch.setattr(release, "KNOWN_ERRORS_FILE", tmp_path / "known.txt")
    release.KNOWN_ERRORS_FILE.write_text("# gamla\nModel a.b has no table\n", encoding="utf-8")
    new, old = release.split_errors("x ERROR db Model a.b has no table. \nx ERROR db annat fel\nx INFO ok")
    assert new == ["x ERROR db annat fel"]
    assert len(old) == 1


def test_test_database_is_neutralized_even_when_upgrade_fails(monkeypatch):
    calls = []
    monkeypatch.setattr(release, "databases", lambda container: ["kund"])
    monkeypatch.setattr(release, "installed_modules", lambda *args: ["modul"])
    monkeypatch.setattr(release, "run_command", lambda command, **kwargs: calls.append(command))

    def fail(*args):
        raise release.ReleaseError("fel")

    monkeypatch.setattr(release, "upgrade", fail)
    with pytest.raises(release.ReleaseError):
        release._upgrade_test(["modul"])
    assert any("neutralize" in command for command in calls)


def test_upgrade_runs_base_so_new_dependencies_follow(monkeypatch):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        return release.subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(release.subprocess, "run", run)
    release.upgrade("behallare", "kund")
    assert commands[0][commands[0].index("-u") + 1] == "base"


def _approved(sha):
    return {"heads": {"kund": sha}, "approved": "nu"}


def test_approved_commit_is_planned(repo):
    new = _commit(repo["test"], "modul/y.py", "y = 1")
    move = deploy.plan_moves([repo], _approved(new))[0]
    assert (move["to"], move["modules"], move["problem"]) == (new, ["modul"], "")


def test_dirty_production_blocks_the_move(repo):
    new = _commit(repo["test"], "modul/y.py", "y = 1")
    (repo["prod"] / "modul" / "__manifest__.py").write_text("{}", encoding="utf-8")
    assert "inte är committade" in deploy.plan_moves([repo], _approved(new))[0]["problem"]


def test_diverged_production_blocks_the_move(repo):
    new = _commit(repo["test"], "modul/y.py", "y = 1")
    other = _commit(repo["prod"], "modul/z.py", "z = 1")
    _git(repo["test"], "fetch", "-q")
    assert release.head(repo["prod"]) == other
    assert "inte ingår" in deploy.plan_moves([repo], _approved(new))[0]["problem"]


def test_production_that_is_already_ahead_is_left_alone(repo):
    approved = release.head(repo["test"])
    _commit(repo["prod"], "modul/z.py", "z = 1")
    _git(repo["test"], "fetch", "-q")
    assert deploy.plan_moves([repo], _approved(approved)) == []


def test_copies_are_not_upgraded(monkeypatch):
    monkeypatch.setattr(release, "databases", lambda container: ["kund", "kund_t1", "kund_acc", "x_ci"])
    monkeypatch.setattr(release, "installed_modules", lambda container, database, modules: modules)
    assert deploy.plan_upgrades(["modul"]) == {"kund": ["modul"]}


def test_expected_version():
    assert deploy.expected_version("{'version': '1.2'}") == "19.0.1.2"
    assert deploy.expected_version("{'version': '19.0.2.0'}") == "19.0.2.0"


def _prepare_deploy(monkeypatch, tmp_path, calls, upgrade):
    monkeypatch.setattr(deploy, "BACKUP_ROOT", tmp_path)
    monkeypatch.setattr(deploy, "backup_databases",
                        lambda databases, folder: folder.mkdir(parents=True) or calls.append("backup"))
    monkeypatch.setattr(deploy, "move_code", lambda moves: calls.append("kod"))
    monkeypatch.setattr(release, "upgrade", upgrade)
    monkeypatch.setattr(deploy, "wrong_versions", lambda moves, upgrades: calls.append("version") or [])
    monkeypatch.setattr(deploy, "restart_and_check", lambda: calls.append("omstart"))


def test_backup_comes_first_and_restart_last(monkeypatch, tmp_path):
    calls = []
    _prepare_deploy(monkeypatch, tmp_path, calls, lambda *args: calls.append("-u"))
    deploy.deploy([], {"kund": ["modul"]})
    assert calls == ["backup", "kod", "-u", "version", "omstart"]


def test_failed_upgrade_does_not_restart(monkeypatch, tmp_path):
    calls = []

    def fail(*args):
        raise release.ReleaseError("fel")

    _prepare_deploy(monkeypatch, tmp_path, calls, fail)
    with pytest.raises(release.ReleaseError):
        deploy.deploy([], {"kund": ["modul"]})
    assert "omstart" not in calls


def test_approve_refuses_code_that_changed_after_update(monkeypatch, tmp_path, repo):
    record = {"id": "aaa", "time": "nu", "ok": True, "heads": {"kund": release.head(repo["test"])}}
    monkeypatch.setattr(release, "UPDATE_FILE", tmp_path / "last.json")
    monkeypatch.setattr(release, "APPROVED_FILE", tmp_path / "approved.json")
    release.UPDATE_FILE.write_text(json.dumps(record), encoding="utf-8")
    _commit(repo["test"], "modul/y.py", "y = 1")
    with pytest.raises(release.ReleaseError):
        release.approve([repo], True, "aaa")
    assert not release.APPROVED_FILE.exists()


def _updated(monkeypatch, tmp_path, repo, number):
    """Lägger upp en lyckad uppdatering med testets nuvarande kod."""
    monkeypatch.setattr(release, "UPDATE_FILE", tmp_path / "last.json")
    monkeypatch.setattr(release, "APPROVED_FILE", tmp_path / "approved.json")
    monkeypatch.setattr(release, "HISTORY_FILE", tmp_path / "history.jsonl")
    record = {"id": number, "time": "nu", "ok": True, "heads": {"kund": release.head(repo["test"])}}
    release.remember(record)
    release.UPDATE_FILE.write_text(json.dumps(record), encoding="utf-8")


def test_approve_with_the_right_number(monkeypatch, tmp_path, repo):
    _updated(monkeypatch, tmp_path, repo, "aaa")
    release.approve([repo], True, "aaa")
    assert json.loads(release.APPROVED_FILE.read_text(encoding="utf-8"))["id"] == "aaa"


def test_approve_lists_what_a_later_update_added(monkeypatch, tmp_path, repo):
    _updated(monkeypatch, tmp_path, repo, "aaa")
    _commit(repo["test"], "modul/annans.py", "y = 1")
    _updated(monkeypatch, tmp_path, repo, "bbb")
    with pytest.raises(release.ReleaseError, match="modul/annans.py"):
        release.approve([repo], True, "aaa")
    assert not release.APPROVED_FILE.exists()


def test_approve_requires_a_number(monkeypatch, tmp_path, repo):
    _updated(monkeypatch, tmp_path, repo, "aaa")
    with pytest.raises(release.ReleaseError, match="--nummer"):
        release.approve([repo], True)
    assert not release.APPROVED_FILE.exists()
