"""Göralistan: ackumulering, stängning bara efter lyckad kontroll, historik och mailutlösning."""

from __future__ import annotations

import sys
from datetime import date, datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ledger  # noqa: E402
import vwatch  # noqa: E402
from versions import Finding  # noqa: E402

DAY1, DAY2 = date(2026, 12, 27), date(2026, 12, 28)
REGISTRY = {"services": [{"name": "Ollama"}, {"name": "Qdrant"}]}


def _empty():
    return {"schema": 1, "updated": "", "items": {}, "runs": []}


def _update(book, findings, day, scopes=frozenset(), **kw):
    ledger.update(book, findings, {}, day, set(scopes), set(), **kw)


def _ollama(version="v0.40.26"):
    return Finding("update", "Ollama", f"update:Ollama:{version}", f"Ollama → {version}")


def test_new_patch_release_is_the_same_item():
    book = _empty()
    _update(book, [_ollama()], DAY1)
    _update(book, [_ollama("v0.40.27")], DAY2)
    assert list(book["items"]) == ["update:Ollama"]
    item = book["items"]["update:Ollama"]
    assert (item["first_seen"], item["last_seen"]) == ("2026-12-27", "2026-12-28")
    assert "0.40.27" in item["title"]


def test_item_stays_open_when_check_did_not_succeed():
    book = _empty()
    _update(book, [_ollama()], DAY1)
    _update(book, [], DAY2, scopes={"svc:Qdrant"})
    assert book["items"]["update:Ollama"]["status"] == "open"


def test_item_resolves_after_successful_check_and_reopen_keeps_history():
    book = _empty()
    _update(book, [_ollama()], DAY1)
    _update(book, [], DAY2, scopes={"svc:Ollama"})
    assert book["items"]["update:Ollama"]["resolved_on"] == "2026-12-28"
    _update(book, [_ollama("v0.41.0")], date(2027, 1, 5))
    assert book["items"]["update:Ollama"]["status"] == "open"
    assert book["items"]["update:Ollama@2026-12-28"]["status"] == "resolved"


def test_failed_probe_removes_the_scope():
    error = Finding("probe_error", "Ollama", "probe_error:Ollama", "fel")
    scopes = ledger.checked_scopes(REGISTRY, [error], [], set(), [])
    assert "svc:Ollama" not in scopes and "major" not in scopes
    assert "svc:Qdrant" in scopes and "drift" in scopes


def test_silent_os_failure_and_inventory_error_do_not_close():
    scopes = ledger.checked_scopes(REGISTRY, [], ["  Ubuntu                    24.04           EOL okänt ()"],
                                   set(), ["docker: nere"])
    assert not scopes & {"os_apt", "os_eol", "os_sealed", "drift"}


def test_successful_os_rows_are_checked():
    rows = ["  Ubuntu apt                0 väntar        0 säkerhet",
            "  Hemligheter (tmpfs)       upplåst         alla 2 finns"]
    assert {"os_apt", "os_sealed"} <= ledger.checked_scopes(REGISTRY, [], rows, set(), [])


def test_stopped_container_stays_until_it_is_up_again():
    book = _empty()
    down = Finding("drift", "qdrant", "drift:down:qdrant:2026-12-27", "qdrant nere")
    _update(book, [down], DAY1)
    _update(book, [], DAY2, scopes={"drift"}, containers={"qdrant": "down"})
    assert book["items"]["drift:down:qdrant"]["status"] == "open"
    _update(book, [], DAY2, scopes={"drift"}, containers={"qdrant": "up"})
    assert book["items"]["drift:down:qdrant"]["status"] == "resolved"


def test_major_is_watched_and_new_container_event_is_skipped():
    book = _empty()
    _update(book, [Finding("major", "Neo4j", "major:neo4j:2026.11.0", "ny"),
                   Finding("drift", "x", "drift:new:x", "ny container")], DAY1)
    assert list(book["items"]) == ["major:neo4j"]
    assert book["items"]["major:neo4j"]["status"] == "watching"
    assert ledger.open_items(book) == []


def test_first_seen_comes_from_earlier_report_state():
    book = _empty()
    _update(book, [_ollama()], DAY1, reported={"update:Ollama:v0.40.26": "2026-12-25T06:46:31"})
    assert book["items"]["update:Ollama"]["first_seen"] == "2026-12-25"


def test_mail_goes_out_while_something_is_open():
    book = _empty()
    _update(book, [_ollama()], DAY1)
    subject, body = vwatch._compose(DAY2, [], {}, [], "", book, "")
    assert "0 nytt, 1 öppna" in subject
    assert "GÖRALISTA per 2026-12-28: 1 öppna" in body and "[1 d]" in body


def test_no_mail_when_nothing_is_new_or_open():
    assert vwatch._compose(DAY1, [], {}, [], "", _empty(), "")[0] == ""


def test_notes_manual_close_and_unknown_id():
    book = _empty()
    _update(book, [_ollama()], DAY1)
    ledger.add_note(book, "update:Ollama", "uppgraderad", DAY2, resolve=True)
    assert book["items"]["update:Ollama"]["status"] == "resolved"
    with pytest.raises(KeyError):
        ledger.add_note(book, "finns-inte", "x", DAY2)


def test_save_roundtrip_and_corrupt_file_raises(tmp_path):
    path = tmp_path / "data" / "g.json"
    book = _empty()
    _update(book, [_ollama()], DAY1)
    ledger.record_run(book, datetime(2026, 12, 27, 6, 45), services=2, failed_checks=0)
    ledger.save(book, path)
    assert ledger.load(path)["runs"][0]["found"] == 1
    path.write_text("{trasig", encoding="utf-8")
    with pytest.raises(ValueError):
        ledger.load(path)
