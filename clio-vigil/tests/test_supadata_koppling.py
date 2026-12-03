"""
test_supadata_koppling.py — Supadata-genvägen förbi Whisper.

Täcker den nya kopplingen: supadata_transcriber.mark_transcript_found() sätter
transcript_path utan att röra state, och transcriber.transcribe_item() hoppar
Whisper och går direkt till 'transcribed' när transcript_path redan finns.

Inget Odoo- eller GPU-beroende — körs lokalt.
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

_VIGIL_ROOT = Path(__file__).parent.parent
if str(_VIGIL_ROOT) not in sys.path:
    sys.path.insert(0, str(_VIGIL_ROOT))


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript("""
        CREATE TABLE vigil_items (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            url               TEXT NOT NULL UNIQUE,
            domain            TEXT NOT NULL,
            source_type       TEXT NOT NULL,
            title             TEXT,
            language          TEXT,
            state             TEXT DEFAULT 'discovered',
            state_updated_at  TEXT,
            transcript_path   TEXT,
            audio_path        TEXT,
            whisper_segment   INTEGER DEFAULT 0,
            whisper_model     TEXT DEFAULT 'medium',
            priority_score    REAL DEFAULT 0.0,
            error_message     TEXT
        );
        CREATE TABLE transcription_queue (
            item_id      INTEGER,
            started_at   TEXT,
            completed_at TEXT
        );
    """)
    c.execute(
        """INSERT INTO vigil_items (url, domain, source_type, title, state)
           VALUES ('https://test.vigil/yt-01', 'ufo', 'youtube', 'Testvideo', 'queued')"""
    )
    c.commit()
    return c


def test_mark_transcript_found_behaller_state(conn):
    """Supadata-fyndet ska bara sätta transcript_path — state (queued) ska vara oförändrat
    så att downloader.py fortfarande hämtar mediafilen."""
    from supadata_transcriber import mark_transcript_found

    mark_transcript_found(conn, 1, "/data/transcripts/vigil_1.json")

    row = conn.execute("SELECT state, transcript_path FROM vigil_items WHERE id=1").fetchone()
    assert row["state"] == "queued"
    assert row["transcript_path"] == "/data/transcripts/vigil_1.json"


def test_transcribe_item_hoppar_whisper_med_befintligt_transkript(conn, monkeypatch):
    """Om transcript_path redan är satt (av Supadata) ska transcribe_item() gå direkt
    till 'transcribed' utan att anropa Whisper/Parakeet."""
    import transcriber

    conn.execute(
        "UPDATE vigil_items SET state='downloaded', transcript_path=? WHERE id=1",
        ("/data/transcripts/vigil_1.json",),
    )
    conn.commit()

    def _fail_if_called(*args, **kwargs):
        raise AssertionError("Whisper/Parakeet ska inte anropas när transcript_path redan finns")

    monkeypatch.setattr(transcriber, "download_audio", _fail_if_called, raising=False)

    ok = transcriber.transcribe_item(conn, 1, {"transcription_profile": "default", "whisper_model": "kb-whisper-medium"})

    assert ok is True
    row = conn.execute("SELECT state FROM vigil_items WHERE id=1").fetchone()
    assert row["state"] == "transcribed"


def test_transcribe_item_kor_whisper_utan_transkript(conn, monkeypatch):
    """Utan transcript_path ska den vanliga vägen (Whisper) fortfarande anropas —
    regressionsskydd så att genvägen inte kapar normala poster."""
    import transcriber

    conn.execute("UPDATE vigil_items SET state='downloaded' WHERE id=1")
    conn.commit()

    called = {}

    def _fake_download_audio(item):
        called["hit"] = True
        raise RuntimeError("stoppa här — vi testar bara att vägen når hit")

    monkeypatch.setattr(transcriber, "download_audio", _fake_download_audio, raising=False)

    with pytest.raises(RuntimeError):
        transcriber.transcribe_item(conn, 1, {"transcription_profile": "default", "whisper_model": "kb-whisper-medium"})

    assert called.get("hit") is True
