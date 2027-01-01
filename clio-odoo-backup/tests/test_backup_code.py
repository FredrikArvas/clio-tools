"""Tester för sparandet av kod och versioner. Ingen Docker behövs."""

import json
import sys
import tarfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import backup_code as backup  # noqa: E402


def _folder(tmp_path):
    folder = tmp_path / "addons"
    (folder / "modul" / "__pycache__").mkdir(parents=True)
    (folder / "modul" / "__manifest__.py").write_text("{}", encoding="utf-8")
    (folder / "modul" / "__pycache__" / "x.pyc").write_bytes(b"x")
    (folder / ".env").write_text("HEMLIG=1", encoding="utf-8")
    (folder / ".env.example").write_text("HEMLIG=", encoding="utf-8")
    return folder


def test_archive_holds_code_but_no_secrets(tmp_path):
    name = backup.archive_folder(_folder(tmp_path), "mnt_addons_x", tmp_path / "code")
    with tarfile.open(tmp_path / "code" / name) as tar:
        assert sorted(tar.getnames()) == [".env.example", "modul/__manifest__.py"]


def test_new_archive_only_when_content_changes(tmp_path):
    folder = _folder(tmp_path)
    first = backup.archive_folder(folder, "a", tmp_path / "code")
    assert backup.archive_folder(folder, "a", tmp_path / "code") == first
    (folder / "modul" / "__manifest__.py").write_text("{'version': '2'}", encoding="utf-8")
    assert backup.archive_folder(folder, "a", tmp_path / "code") != first
    assert len(list((tmp_path / "code").iterdir())) == 2


def _fake_server(monkeypatch, folder, failing_database=""):
    monkeypatch.setattr(backup, "mounted_folders", lambda: [(str(folder), "/mnt/addons/x")])
    monkeypatch.setattr(backup, "describe_container", lambda name: {"tag": name, "id": "sha256:abc"})
    monkeypatch.setattr(backup, "is_git_folder", lambda path: False)
    monkeypatch.setattr(backup, "_query", lambda database, sql: ["kund", "annan"])

    def versions(name):
        if name == failing_database:
            raise backup.BackupError("trasig")
        return {"base": "19.0.1.3"}

    monkeypatch.setattr(backup, "module_versions", versions)


def test_manifest_ties_code_to_the_days_dumps(tmp_path, monkeypatch):
    _fake_server(monkeypatch, _folder(tmp_path))
    root = tmp_path / "backup"
    assert backup.main(["--root", str(root), "--date", "2027-01-01", "--no-images"]) == 0
    manifest = json.loads((root / "postgres" / "2027-01-01" / "versions.json").read_text(encoding="utf-8"))
    assert (root / "code" / manifest["folders"][0]["archive"]).is_file()
    assert manifest["databases"]["kund"] == {"base": "19.0.1.3"}


def test_one_failure_is_reported_and_the_rest_is_saved(tmp_path, monkeypatch):
    _fake_server(monkeypatch, _folder(tmp_path), failing_database="kund")
    root = tmp_path / "backup"
    assert backup.main(["--root", str(root), "--date", "2027-01-01", "--no-images"]) == 1
    manifest = json.loads((root / "postgres" / "2027-01-01" / "versions.json").read_text(encoding="utf-8"))
    assert "annan" in manifest["databases"] and "kund" not in manifest["databases"]
    assert manifest["errors"] and manifest["folders"]


def test_failed_command_shows_the_whole_error(monkeypatch):
    class Result:
        returncode, stdout, stderr = 1, "", "första raden\nsista raden"

    monkeypatch.setattr(backup.subprocess, "run", lambda *args, **kwargs: Result())
    with pytest.raises(backup.BackupError, match="första raden"):
        backup.run_command(["docker", "inspect", "x"])


def test_only_code_mounts_are_saved(tmp_path, monkeypatch):
    mounts = [{"Type": "bind", "Source": str(tmp_path), "Destination": destination}
              for destination in ("/etc/odoo", "/mnt/addons/x")]
    monkeypatch.setattr(backup, "run_command", lambda command: json.dumps(mounts))
    assert backup.mounted_folders() == [(str(tmp_path), "/mnt/addons/x")]
