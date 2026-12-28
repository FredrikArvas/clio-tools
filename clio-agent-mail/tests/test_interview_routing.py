"""Tråd-routing för intervjusvar: rätt tråd och rätt avsändare krävs."""
import configparser
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import classifier  # noqa: E402
import state  # noqa: E402

PARTICIPANT = "deltagare"
THREAD = "<trad>"
OPENER = "<inbjudan>"


@pytest.fixture
def database(tmp_path):
    """Testdatabas med en aktiv session och en skickad inbjudan."""
    path = tmp_path / "state.db"
    state.init_db(path)
    state.create_interview_session(THREAD, PARTICIPANT, db_path=path)
    state.save_outbound_interview_reply(
        thread_id=THREAD, account="clio", sender="clio", subject="Intervju",
        body="Första frågan", message_id=OPENER, db_path=path,
    )
    with patch("state.DB_PATH", path):
        yield path


def _is_interview(sender=PARTICIPANT, in_reply_to="", references=""):
    mail = SimpleNamespace(sender=sender, in_reply_to=in_reply_to, references=references)
    return classifier._get_active_interview_by_thread(mail) is not None


def test_reply_to_opener_is_interview(database):
    assert _is_interview(in_reply_to=OPENER)


def test_references_also_match_thread(database):
    assert _is_interview(references=f"<annat> {OPENER}")


def test_sender_is_compared_in_lowercase(database):
    assert _is_interview(sender=f"Namn <{PARTICIPANT.upper()}>", in_reply_to=OPENER)


def test_new_mail_from_participant_is_not_interview(database):
    assert not _is_interview()


def test_other_sender_in_thread_is_not_interview(database):
    assert not _is_interview(sender="nagon-annan", in_reply_to=OPENER)


def test_stopped_session_is_not_interview(database):
    state.stop_interview_session(THREAD, db_path=database)
    assert not _is_interview(in_reply_to=OPENER)


def test_classify_does_not_crash_without_session(database):
    mail = SimpleNamespace(
        account="clio", sender="okand", subject="Hej", body="Hej",
        in_reply_to="", references="", attachments=[],
    )
    with patch("classifier._get_permission", return_value="denied"):
        result = classifier.classify(mail, set(), configparser.ConfigParser())
    assert result.action != classifier.ACTION_INTERVIEW
