"""Tester för winget-rapporten — ingen Windows-dator, inget nätverk."""

from __future__ import annotations

import base64
import json
import sys
from datetime import date, datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ledger  # noqa: E402
import winget_checks  # noqa: E402
import winget_receive  # noqa: E402

TODAY = date(2026, 12, 28)


def table(*rows, header=("Name", "Id", "Version", "Available", "Source")):
    line = lambda cells: f"{cells[0]:<30}{cells[1]:<30}{cells[2]:<16}{cells[3]:<16}{cells[4]}"  # noqa: E731
    return "\r\n".join(["   - \r   \\ \r" + line(header), "-" * 100, *map(line, rows),
                        f"{len(rows)} upgrades available.", ""])


DOCKER = ("Docker Desktop", "Docker.DockerDesktop", "4.68.0", "4.103.0", "winget")
ZOOM = ("Zoom Workplace", "Zoom.Zoom.EXE", "7.2.5 (51704)", "7.3.0 (55624)", "winget")


def message(output, exit_code=0):
    return base64.b64encode(json.dumps({"exit_code": exit_code, "output": output}).encode()) + b"\r\n"


def test_parses_rows_with_spaces_and_swedish_header():
    found = winget_checks.parse_upgrades(
        table(DOCKER, ZOOM, header=("Namn", "Id", "Version", "Tillgänglig", "Källa")))
    assert [p["id"] for p in found] == ["Docker.DockerDesktop", "Zoom.Zoom.EXE"]
    assert found[1]["available"] == "7.3.0 (55624)"


def test_no_table_means_nothing_to_update():
    assert winget_checks.parse_upgrades("No installed package found matching input criteria.\r\n") == []


def test_unreadable_table_is_an_error_not_an_empty_list():
    with pytest.raises(ValueError):
        winget_checks.parse_upgrades("Name Id\n" + "-" * 40 + "\nfoo bar\n")


def test_store_and_check_reports_updates(tmp_path):
    assert winget_receive.store("laptop", message(table(DOCKER)), datetime(2026, 12, 28, 7), tmp_path) == 1
    findings, overview = winget_checks.check(TODAY, tmp_path)
    assert findings[0].title == "Dator laptop: 1 program att uppdatera"
    assert "4.68.0 → 4.103.0" in findings[0].detail
    assert winget_checks.fresh_hosts(overview) == {"laptop"}


@pytest.mark.parametrize("host, raw", [
    ("../x", message(table(DOCKER))),
    ("laptop", b"inte base64!"),
    ("laptop", message(table(DOCKER), exit_code=1)),
    ("laptop", b"A" * (winget_receive.MAX_BYTES + 1)),
], ids=["datornamn", "base64", "exitkod", "storlek"])
def test_bad_input_is_rejected_and_nothing_written(tmp_path, host, raw):
    with pytest.raises(ValueError):
        winget_receive.store(host, raw, datetime(2026, 12, 28), tmp_path)
    assert not list(tmp_path.iterdir())


def test_silent_computer_is_stale_and_keeps_its_item_open(tmp_path):
    winget_receive.store("laptop", message(table(DOCKER)), datetime(2026, 12, 1), tmp_path)
    findings, overview = winget_checks.check(TODAY, tmp_path)
    assert [f.kind for f in findings] == ["winget_stale"]
    assert winget_checks.fresh_hosts(overview) == set()


def test_ledger_closes_item_only_after_fresh_report(tmp_path):
    book = {"schema": 1, "items": {}, "runs": []}

    def run(findings, overview):
        scopes = ledger.checked_scopes({}, findings, overview, set(), [])
        ledger.update(book, findings, {}, TODAY, scopes, set())
        return book["items"]["winget:laptop"]["status"]

    winget_receive.store("laptop", message(table(DOCKER)), datetime(2026, 12, 28), tmp_path)
    assert run(*winget_checks.check(TODAY, tmp_path)) == "open"
    assert run([], []) == "open"
    winget_receive.store("laptop", message("Inget att uppdatera."), datetime(2026, 12, 28), tmp_path)
    assert run(*winget_checks.check(TODAY, tmp_path)) == "resolved"


@pytest.mark.parametrize("version, available, expected", [
    ("2.9.8", "2.9.10", True),
    ("7.2.5 (51704)", "7.2.6 (51800)", True),
    ("4.68.0", "4.103.0", False),
    ("161.0", "162.0", False),
    ("< 3.14.7", "3.15.3", False),
    ("Unknown", "1.0", False),
])
def test_fix_means_same_first_two_parts(version, available, expected):
    assert winget_checks.is_fix({"version": version, "available": available}) is expected


def test_fixes_are_counted_but_not_listed(tmp_path):
    deno = ("Deno", "DenoLand.Deno", "2.9.8", "2.9.10", "winget")
    winget_receive.store("laptop", message(table(DOCKER, deno)), datetime(2026, 12, 28), tmp_path)
    findings, overview = winget_checks.check(TODAY, tmp_path)
    assert "Deno" not in findings[0].detail and "1 rena rättningar" in findings[0].detail
    winget_receive.store("laptop", message(table(deno)), datetime(2026, 12, 28), tmp_path)
    findings, overview = winget_checks.check(TODAY, tmp_path)
    assert findings == [] and winget_checks.fresh_hosts(overview) == {"laptop"}


def test_list_shows_pasteable_command_and_rejects_unsafe_id(tmp_path):
    bad = ("Ond", "x;calc", "1.0", "2.0", "winget")
    winget_receive.store("laptop", message(table(DOCKER, bad)), datetime(2026, 12, 28), tmp_path)
    findings, overview = winget_checks.check(TODAY, tmp_path)
    book = {"schema": 1, "items": {}, "runs": []}
    ledger.update(book, findings, {}, TODAY, ledger.checked_scopes({}, findings, overview, set(), []), set())
    rows = [row.strip() for row in ledger.render(book, TODAY)]
    assert any(row.startswith("winget upgrade --id Docker.DockerDesktop --exact   # Docker") for row in rows)
    assert "# Ond: 1.0 → 2.0" in rows and not any("--id x;calc" in row for row in rows)
