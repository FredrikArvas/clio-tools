"""Tester för gallringen."""

import json
import os
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import prune_backups as prune  # noqa: E402

TODAY = date(2027, 1, 1)


def _days(count):
    return [TODAY - timedelta(days=offset) for offset in range(count)]


def test_keeps_days_weeks_and_months():
    keep = prune.dates_to_keep(_days(500))
    assert set(_days(7)) <= keep
    assert date(2026, 12, 13) in keep          # söndagen i en tidigare vecka
    assert date(2026, 2, 28) in keep           # sista i tolfte månaden bakåt
    assert date(2026, 1, 31) not in keep       # trettonde månaden
    assert len(keep) <= 7 + 5 + 12


def test_old_copies_stay_when_backups_stopped():
    old = [date(2025, 3, day) for day in range(1, 8)]
    assert prune.dates_to_keep(old) == set(old)


def _day_folder(root, day, archive=None):
    folder = root / "postgres" / day.isoformat()
    folder.mkdir(parents=True)
    if archive:
        manifest = {"folders": [{"archive": archive}], "containers": {}}
        (folder / "versions.json").write_text(json.dumps(manifest), encoding="utf-8")


def _archive(root, name):
    path = root / "code" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    os.utime(path, (0, 0))
    return path


def test_dry_run_removes_nothing(tmp_path):
    for day in _days(40):
        _day_folder(tmp_path, day)
    removed = prune.prune(tmp_path, is_run=False)
    assert removed and all(path.exists() for path in removed)


def test_removes_expired_folders_and_unused_code(tmp_path):
    for day in _days(40):
        _day_folder(tmp_path, day, "used.tar.gz")
    (tmp_path / "postgres" / "manuell").mkdir()
    used, unused = _archive(tmp_path, "used.tar.gz"), _archive(tmp_path, "unused.tar.gz")
    removed = prune.prune(tmp_path, is_run=True)
    assert used.exists() and not unused.exists()
    assert (tmp_path / "postgres" / "manuell").is_dir()
    assert not any(path.exists() for path in removed)


def test_unreadable_manifest_keeps_all_code(tmp_path):
    _day_folder(tmp_path, TODAY, "used.tar.gz")
    (tmp_path / "postgres" / TODAY.isoformat() / "versions.json").write_text("{", encoding="utf-8")
    other = _archive(tmp_path, "other.tar.gz")
    prune.prune(tmp_path, is_run=True)
    assert other.exists()


def test_missing_root_is_an_error(tmp_path):
    assert prune.main(["--root", str(tmp_path / "saknas"), "--run"]) == 1
