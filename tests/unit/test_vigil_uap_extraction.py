"""UAP-extraktion i clio-vigil: incidenter ur poddar och textposter → uap.encounter.

Täcker de tre lagren:
  - classifiers/uap_classifier.py   pass 2 (Sonnet): klassa incidenter i ett fönster
  - classifiers/uap_extractor.py    pass 1 (Ollama) + fönster + hela posten
  - classifiers/uap_pipeline.py     urval, Odoo-skrivning, markering
  - classifiers/uap_encounter_writer.py  encounter + passage + artikellänk
Beslut: poddar klassas efter transkribering, flera encounters per post, bara
förstahandsberättelser i version 1, omkörning skapar inga dubbletter.
"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "clio-vigil"))

import claude_backend  # noqa: E402
import orchestrator  # noqa: E402
from classifiers import (  # noqa: E402
    uap_classifier, uap_encounter_writer, uap_extractor, uap_pipeline,
)

LONG_TEXT = "A witness describes a bright object hovering over the lake at night. " * 8
FOOTER = "\n\n---\n📊 Tokens: ~120 (svar) | ~400 (session)\n🎪 *Ett skämt*"


def _incident(**overrides):
    base = {
        "title": "Lake hover", "summary_sv": "Ett ljus svävade över sjön.",
        "speaker": "Anna", "source_role": "first_hand",
        "date_text": "sommaren 1976", "date_iso": None, "location": "Vänern",
        "start": "00:42:15", "end": "00:50:10",
        "quote": "a bright object hovering over the lake",
        "confidence": 0.9, "encounter_class": "2", "discourse_level": "2",
        "official_response": "A", "eth_origin": "2", "intelligence_indicator": "1",
        "obs_antigravity": True, "obs_instant_accel": False, "obs_hypersonic": False,
        "obs_low_observability": False, "obs_transmedium": False,
    }
    base.update(overrides)
    return base


def _answer(*incidents):
    return json.dumps({"incidents": list(incidents)})


class FakeRunner:
    STATUS_OK, STATUS_LIMIT, STATUS_ERROR = "ok", "limit", "error"

    def __init__(self):
        self.status = "ok"
        self.text = _answer(_incident())
        self.calls = []

    def run_claude(self, role, prompt, model, workdir, system_prompt=None,
                   max_turns=None, timeout_s=None):
        self.calls.append({"model": model, "prompt": prompt, "system_prompt": system_prompt})
        return SimpleNamespace(status=self.status, is_ok=self.status == "ok",
                               text=self.text, message=f"status {self.status}")


@pytest.fixture
def runner(monkeypatch, tmp_path):
    fake = FakeRunner()
    monkeypatch.setattr(claude_backend, "load_runner", lambda: fake)
    monkeypatch.setattr(claude_backend, "_is_limited", False)
    monkeypatch.setattr(claude_backend, "CLAUDE_WORKDIR", tmp_path / "claude-work")
    return fake


@pytest.fixture
def conn(tmp_path):
    c = orchestrator.init_db(tmp_path / "vigil.db")
    yield c
    c.close()


class FakeModel:
    def __init__(self, store, name):
        self.store, self.name = store, name

    def search_read(self, domain, fields, limit=None):
        rows = self.store.setdefault(self.name, [])
        for field, op, value in domain:
            assert op == "="
            rows = [r for r in rows if r.get(field) == value]
        return [{"id": r["id"]} for r in rows][:limit]

    def create(self, vals):
        rows = self.store.setdefault(self.name, [])
        record = {"id": len(rows) + 100, **vals}
        rows.append(record)
        return record["id"]

    def write(self, ids, vals):
        for row in self.store.setdefault(self.name, []):
            if row["id"] in ids:
                row.setdefault("writes", []).append(vals)
        return True


class FakeOdoo:
    def __init__(self):
        self.store = {}

    def __getitem__(self, name):
        return FakeModel(self.store, name)

    def rows(self, name):
        return self.store.get(name, [])


@pytest.fixture
def odoo():
    env = FakeOdoo()
    for url in ("https://pod/ep1", "https://news/1", "https://news/2"):
        env["clio.media.article"].create({"url": url})
    return env


def _write_transcript(tmp_path, segments, name="t.json"):
    path = tmp_path / name
    path.write_text(json.dumps(segments), encoding="utf-8")
    return str(path)


def _add_item(conn, url, state, *, description=LONG_TEXT, transcript=None,
              source_type="rss", raw=None, priority=0.5):
    item_id = orchestrator.upsert_item(conn, url=url, domain="ufo", source_type=source_type,
                                       title=f"Title {url}", raw_metadata=json.dumps(raw or {}))
    conn.execute(
        "UPDATE vigil_items SET state=?, description=?, transcript_path=?, priority_score=? "
        "WHERE id=?", (state, description, transcript, priority, item_id))
    conn.commit()
    return item_id


def _item_row(conn, item_id):
    return conn.execute("SELECT state, raw_metadata FROM vigil_items WHERE id=?",
                        (item_id,)).fetchone()


def _marker(conn, item_id):
    return json.loads(_item_row(conn, item_id)[1]).get("uap_extract")


# --- delad kriteriemodul --------------------------------------------------------------

def test_criteria_normalizes_invalid_values():
    criteria = uap_classifier.load_criteria()
    result = criteria.normalize_classification(
        {"encounter_class": 7, "eth_origin": "3", "intelligence_indicator": "x",
         "obs_antigravity": "true", "obs_transmedium": 1})
    assert result["encounter_class"] is False
    assert result["eth_origin"] == "3"
    assert result["intelligence_indicator"] is False
    assert result["obs_antigravity"] is True
    assert result["obs_transmedium"] is False


# --- pass 2: klassificeraren ----------------------------------------------------------

def test_parse_timestamp_handles_formats():
    assert uap_classifier.parse_timestamp("00:42:15") == 2535
    assert uap_classifier.parse_timestamp("[01:00:00]") == 3600
    assert uap_classifier.parse_timestamp("42:15") == 2535
    assert uap_classifier.parse_timestamp(None) is None
    assert uap_classifier.parse_timestamp("snart") is None


def test_classify_window_uses_sonnet_and_returns_candidate(runner):
    runner.text = "Här är svaret:\n" + _answer(_incident()) + FOOTER
    window = "[00:42:15] A witness: a bright object hovering over the lake at night."

    result = uap_classifier.classify_window("Pod", window)

    assert runner.calls[0]["model"] == claude_backend.MODEL_SONNET
    assert "ENCOUNTER CLASSIFICATION" in runner.calls[0]["system_prompt"]
    incident = result["incidents"][0]
    assert result["error"] is None
    assert incident["is_candidate"] is True
    assert (incident["start_seconds"], incident["end_seconds"]) == (2535, 3010)
    assert incident["eth_origin"] == "2" and incident["obs_antigravity"] is True


def test_second_hand_and_low_confidence_are_not_candidates(runner):
    runner.text = _answer(_incident(source_role="second_hand"),
                          _incident(confidence=0.4),
                          _incident(encounter_class="5"))
    result = uap_classifier.classify_window("Pod", LONG_TEXT)
    assert [i["is_candidate"] for i in result["incidents"]] == [False, False, False]


def test_invented_quote_is_dropped(runner):
    runner.text = _answer(_incident(quote="a sentence that is not in the material"))
    result = uap_classifier.classify_window("Pod", LONG_TEXT)
    assert result["incidents"][0]["quote"] == ""


def test_invalid_date_and_role_are_normalized(runner):
    runner.text = _answer(_incident(date_iso="1976-13-45", source_role="witness-ish"))
    incident = uap_classifier.classify_window("Pod", LONG_TEXT)["incidents"][0]
    assert incident["date_iso"] is None
    assert incident["source_role"] == "analysis"
    assert incident["is_candidate"] is False


def test_unparseable_answer_gives_error(runner):
    runner.text = "Jag kan inte klassificera detta."
    result = uap_classifier.classify_window("Pod", LONG_TEXT)
    assert result["error"] and result["incidents"] == []


def test_quota_limit_raises(runner):
    runner.status = FakeRunner.STATUS_LIMIT
    with pytest.raises(claude_backend.SubscriptionLimitError):
        uap_classifier.classify_window("Pod", LONG_TEXT)


# --- pass 1: bitar, screening, fönster ------------------------------------------------

def _segments(count, text="x" * 100):
    return [{"start": n * 10, "text": text} for n in range(count)]


def test_build_chunks_keeps_timestamps_and_size_limit():
    chunks = uap_extractor.build_chunks(_segments(30), max_chars=700)
    assert len(chunks) > 1
    assert all(len(c.text) <= 700 + 120 for c in chunks)
    assert chunks[0].text.startswith("[00:00:00]")
    assert chunks[1].start_seconds > 0


def test_load_segments_reads_timestamped_text(tmp_path):
    path = tmp_path / "t.txt"
    path.write_text("[00:01:05] första raden\nfortsättning\n[00:02:00] andra", encoding="utf-8")
    segments = uap_extractor.load_segments(str(path))
    assert [s["start"] for s in segments] == [65, 120]
    assert "fortsättning" in segments[0]["text"]


def test_load_segments_rejects_empty_file(tmp_path):
    path = tmp_path / "t.json"
    path.write_text("  ", encoding="utf-8")
    with pytest.raises(ValueError):
        uap_extractor.load_segments(str(path))


def test_screen_unparseable_answer_passes_to_sonnet():
    chunks = uap_extractor.build_chunks(_segments(2))
    flags = uap_extractor.screen_chunks(chunks, local_call=lambda s, u: "nonsens")
    assert flags == [True]


def test_screen_ollama_down_raises():
    chunks = uap_extractor.build_chunks(_segments(2))
    with pytest.raises(uap_extractor.ExtractionError):
        uap_extractor.screen_chunks(chunks, local_call=lambda s, u: None)


def test_windows_add_context_and_merge_runs():
    chunks = [uap_extractor.Chunk(n * 100, f"chunk{n}") for n in range(10)]
    flags = [False, False, True, False, False, False, False, False, True, False]
    windows = uap_extractor.build_windows(chunks, flags)
    assert len(windows) == 2
    assert windows[0] == "chunk1\nchunk2\nchunk3"
    assert windows[1] == "chunk7\nchunk8\nchunk9"


def test_no_flagged_chunk_means_no_window():
    chunks = [uap_extractor.Chunk(0, "a"), uap_extractor.Chunk(1, "b")]
    assert uap_extractor.build_windows(chunks, [False, False]) == []


def test_extract_incidents_podcast_only_sends_flagged_windows(tmp_path):
    path = _write_transcript(tmp_path, _segments(60))
    seen = []

    def classify(title, window):
        seen.append(window)
        return {"incidents": [{"start_seconds": 30, "speaker": "Anna", "is_candidate": True}],
                "error": None}

    flags_by_call = iter([False, True, False] + [False] * 20)
    result = uap_extractor.extract_incidents(
        "Pod", transcript_path=path,
        local_call=lambda s, u: json.dumps({"has_account": next(flags_by_call)}),
        classify=classify)

    assert result["windows"] == 1 and len(seen) == 1
    assert len(result["candidates"]) == 1


def test_extract_incidents_text_skips_screening():
    calls = []
    result = uap_extractor.extract_incidents(
        "Rubrik", description=LONG_TEXT,
        local_call=lambda s, u: calls.append(1),
        classify=lambda t, w: {"incidents": [], "error": None})
    assert calls == [] and result["windows"] == 1 and result["candidates"] == []


def test_extract_dedupes_same_speaker_within_a_minute():
    def classify(title, window):
        return {"incidents": [
            {"start_seconds": 100, "speaker": "Anna", "is_candidate": True},
            {"start_seconds": 130, "speaker": "Anna", "is_candidate": True},
            {"start_seconds": 140, "speaker": "Bo", "is_candidate": True},
        ], "error": None}

    result = uap_extractor.extract_incidents("Rubrik", description=LONG_TEXT, classify=classify)
    assert [i["speaker"] for i in result["incidents"]] == ["Anna", "Bo"]


# --- Odoo-skrivaren -------------------------------------------------------------------

def _classified(**overrides):
    base = {
        "title": "Lake hover", "summary": "Ett ljus.", "speaker": "Anna",
        "source_role": "first_hand", "date_text": "1976", "date_iso": "1976-07-01",
        "location": "Vänern", "start_seconds": 2535, "end_seconds": 3010,
        "quote": "bright object", "confidence": 0.9, "encounter_class": "2",
        "discourse_level": "2", "official_response": "A", "eth_origin": "2",
        "intelligence_indicator": "1", "obs_antigravity": True, "obs_instant_accel": False,
        "obs_hypersonic": False, "obs_low_observability": False, "obs_transmedium": False,
        "is_candidate": True,
    }
    base.update(overrides)
    return base


ITEM = {"url": "https://pod/ep1", "title": "Pod"}


def test_encounter_key_is_stable_and_minute_bucketed():
    first = uap_encounter_writer.encounter_key("u", _classified(start_seconds=2535), 0)
    again = uap_encounter_writer.encounter_key("u", _classified(start_seconds=2541), 0)
    other = uap_encounter_writer.encounter_key("u", _classified(start_seconds=2700), 0)
    assert first == again != other
    assert first.startswith("VIGIL_")


def test_write_creates_encounter_passage_and_article_link(odoo):
    ids = uap_encounter_writer.write_incidents(odoo, ITEM, [_classified()])

    encounter = odoo.rows("uap.encounter")[0]
    passage = odoo.rows("uap.encounter.passage")[0]
    assert ids == [encounter["id"]]
    assert encounter["status"] == "pending"
    assert encounter["article_ids"] == [(4, 100)]
    assert encounter["date_observed"] == "1976-07-01 12:00:00"
    assert "Talare: Anna" in encounter["research_notes"]
    assert passage["encounter_id"] == encounter["id"]
    assert (passage["start_seconds"], passage["created_by"]) == (2535, "vigil")


def test_write_partial_date_is_not_stored_as_datetime(odoo):
    uap_encounter_writer.write_incidents(odoo, ITEM, [_classified(date_iso=None)])
    assert odoo.rows("uap.encounter")[0]["date_observed"] is False


def test_write_is_idempotent(odoo):
    first = uap_encounter_writer.write_incidents(odoo, ITEM, [_classified()])
    second = uap_encounter_writer.write_incidents(odoo, ITEM, [_classified()])
    assert first == second
    assert len(odoo.rows("uap.encounter")) == 1
    assert len(odoo.rows("uap.encounter.passage")) == 1


def test_write_repairs_missing_passage(odoo):
    uap_encounter_writer.write_incidents(odoo, ITEM, [_classified()])
    odoo.store["uap.encounter.passage"].clear()
    uap_encounter_writer.write_incidents(odoo, ITEM, [_classified()])
    assert len(odoo.rows("uap.encounter")) == 1
    assert len(odoo.rows("uap.encounter.passage")) == 1


def test_two_speakers_in_one_podcast_make_two_encounters(odoo):
    ids = uap_encounter_writer.write_incidents(
        odoo, ITEM, [_classified(), _classified(speaker="Bo", start_seconds=3600)])
    assert len(set(ids)) == 2
    assert len(odoo.rows("uap.encounter.passage")) == 2


def test_missing_article_raises(odoo):
    with pytest.raises(uap_encounter_writer.ArticleMissingError):
        uap_encounter_writer.write_incidents(odoo, {"url": "https://ingen"}, [_classified()])


# --- pipeline -------------------------------------------------------------------------

def _extract_returning(*candidates, errors=0):
    def extract(title, *, transcript_path=None, description=""):
        return {"incidents": list(candidates), "candidates": list(candidates),
                "windows": 1, "errors": errors}
    return extract


def test_candidate_selection(conn, tmp_path):
    transcript = _write_transcript(tmp_path, _segments(3))
    text_id = _add_item(conn, "https://news/1", "queued")
    done_id = _add_item(conn, "https://news/2", "queued",
                        raw={"uap_extract": {"version": 1}})
    podcast_queued = _add_item(conn, "https://pod/q", "queued",
                               raw={"enclosure_url": "https://a.mp3"})
    short_text = _add_item(conn, "https://news/short", "queued", description="Kort")
    youtube = _add_item(conn, "https://yt/1", "queued", source_type="youtube")
    transcribed = _add_item(conn, "https://pod/ep1", "indexed", transcript=transcript)
    downloaded = _add_item(conn, "https://pod/dl", "downloaded",
                           raw={"enclosure_url": "https://b.mp3"})

    picked = {c["id"] for c in uap_pipeline._get_candidates(conn)}

    assert picked == {text_id, transcribed}
    assert not {done_id, podcast_queued, short_text, youtube, downloaded} & picked


def test_text_item_with_candidate_creates_encounter_and_advances_state(conn, odoo):
    item_id = _add_item(conn, "https://news/1", "queued")

    counts = uap_pipeline.run_uap_classifier(
        conn, odoo, extract=_extract_returning(_classified(start_seconds=None)))

    assert counts["imported"] == 1 and counts["classified"] == 1
    assert _item_row(conn, item_id)[0] == "uap_classified"
    assert _marker(conn, item_id)["encounter_ids"] == [odoo.rows("uap.encounter")[0]["id"]]
    assert len(odoo.rows("uap.encounter")) == 1


def test_transcribed_item_keeps_state_and_gets_marker(conn, odoo, tmp_path):
    transcript = _write_transcript(tmp_path, _segments(3))
    item_id = _add_item(conn, "https://pod/ep1", "indexed", transcript=transcript)

    counts = uap_pipeline.run_uap_classifier(
        conn, odoo,
        extract=_extract_returning(_classified(), _classified(speaker="Bo", start_seconds=4000)))

    assert counts["multi"] == 1 and counts["imported"] == 2
    assert _item_row(conn, item_id)[0] == "indexed"          # indexed ligger kvar
    assert len(_marker(conn, item_id)["encounter_ids"]) == 2


def test_no_incident_marks_item_and_creates_nothing(conn, odoo):
    item_id = _add_item(conn, "https://news/1", "queued")

    counts = uap_pipeline.run_uap_classifier(conn, odoo, extract=_extract_returning())

    assert counts["skipped"] == 1
    assert odoo.rows("uap.encounter") == []
    assert _marker(conn, item_id)["incidents"] == 0
    assert uap_pipeline._get_candidates(conn) == []           # tas inte igen


def test_quota_limit_leaves_items_unmarked(conn, odoo):
    ids = [_add_item(conn, f"https://news/{n}", "queued") for n in (1, 2)]

    def extract(title, **kwargs):
        raise claude_backend.SubscriptionLimitError("kvot")

    counts = uap_pipeline.run_uap_classifier(conn, odoo, extract=extract)

    assert counts["deferred"] == 2
    assert [_marker(conn, i) for i in ids] == [None, None]
    assert [_item_row(conn, i)[0] for i in ids] == ["queued", "queued"]


def test_transient_error_leaves_item_unmarked(conn, odoo):
    item_id = _add_item(conn, "https://news/1", "queued")

    def extract(title, **kwargs):
        raise RuntimeError("claude -p timeout")

    counts = uap_pipeline.run_uap_classifier(conn, odoo, extract=extract)

    assert counts["errors"] == 1 and _marker(conn, item_id) is None


def test_missing_article_leaves_item_unmarked(conn, odoo):
    item_id = _add_item(conn, "https://news/utan-artikel", "queued")

    counts = uap_pipeline.run_uap_classifier(conn, odoo, extract=_extract_returning(_classified()))

    assert counts["errors"] == 1
    assert _marker(conn, item_id) is None and odoo.rows("uap.encounter") == []


def test_unreadable_transcript_is_marked_so_it_does_not_block_the_queue(conn, odoo, tmp_path):
    item_id = _add_item(conn, "https://pod/ep1", "indexed",
                        transcript=str(tmp_path / "saknas.json"))

    def extract(title, **kwargs):
        raise FileNotFoundError("saknas.json")

    counts = uap_pipeline.run_uap_classifier(conn, odoo, extract=extract)

    assert counts["errors"] == 1
    assert "failure" in _marker(conn, item_id)
    assert uap_pipeline._get_candidates(conn) == []


def test_ollama_down_defers_transcribed_but_not_text_items(conn, odoo, tmp_path):
    transcript = _write_transcript(tmp_path, _segments(3))
    pod = _add_item(conn, "https://pod/ep1", "indexed", transcript=transcript, priority=0.9)
    text = _add_item(conn, "https://news/1", "queued", priority=0.1)

    def extract(title, *, transcript_path=None, description=""):
        if transcript_path:
            raise uap_extractor.ExtractionError("Ollama nere")
        return {"incidents": [], "candidates": [], "windows": 1, "errors": 0}

    counts = uap_pipeline.run_uap_classifier(conn, odoo, extract=extract)

    assert counts["deferred"] == 1 and counts["classified"] == 1
    assert _marker(conn, pod) is None and _marker(conn, text) is not None


def test_dry_run_changes_nothing(conn, odoo):
    item_id = _add_item(conn, "https://news/1", "queued")
    counts = uap_pipeline.run_uap_classifier(conn, odoo, dry_run=True,
                                             extract=_extract_returning(_classified()))
    assert counts["classified"] == 1
    assert _marker(conn, item_id) is None and odoo.rows("uap.encounter") == []


def test_rerun_after_partial_failure_creates_no_duplicates(conn, odoo, tmp_path):
    transcript = _write_transcript(tmp_path, _segments(3))
    item_id = _add_item(conn, "https://pod/ep1", "indexed", transcript=transcript)
    # En tidigare körning skapade encounter men föll innan markeringen sattes
    uap_encounter_writer.write_incidents(odoo, ITEM, [_classified()])

    uap_pipeline.run_uap_classifier(conn, odoo, extract=_extract_returning(_classified()))

    assert len(odoo.rows("uap.encounter")) == 1
    assert _marker(conn, item_id) is not None
