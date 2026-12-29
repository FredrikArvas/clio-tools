"""Forensic-flödet: inget kapas i tysthet och obesvarade mail markeras inte som skickade."""
import configparser
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import forensic_handler  # noqa: E402
import handlers  # noqa: E402
import state  # noqa: E402

SENDER = "sakkunnig@example.com"
MESSAGE_ID = "<forensic-test@example.com>"


def _mail(body="Vad säger lagen?", subject="Fråga", attachments=()):
    return SimpleNamespace(
        message_id=MESSAGE_ID, account="clio@example.com", sender=SENDER,
        subject=subject, body=body, date_received="2026-01-01",
        attachments=list(attachments),
    )


@pytest.fixture
def config():
    parser = configparser.ConfigParser()
    parser["mail"] = {"notify_address": "admin@example.com", "attachments_dir": "saknas"}
    return parser


@pytest.fixture
def database(tmp_path, monkeypatch):
    path = tmp_path / "state.db"
    state.init_db(path)
    monkeypatch.setenv("FORENSIC_SENDER", SENDER)
    with patch("state.DB_PATH", path):
        yield path


def _status():
    with state.get_connection() as conn:
        return conn.execute("SELECT status FROM mail").fetchone()[0]


def test_question_includes_last_line_of_long_mail():
    body = "\n".join(f"Rad {i}" for i in range(20)) + "\nSista frågan?\n--\nSignatur"
    question, omitted = forensic_handler._extract_question(_mail(body=body))
    assert question.endswith("Sista frågan?")
    assert "Signatur" not in question
    assert omitted == 0


def test_too_long_question_is_reported():
    body = "x" * (forensic_handler.QUESTION_MAX + 100)
    question, omitted = forensic_handler._extract_question(_mail(body=body))
    assert len(question) == forensic_handler.QUESTION_MAX
    assert omitted > 0
    reply = forensic_handler._format_reply(question, "svar", "", question_omitted=omitted)
    assert "lästes inte" in reply


@pytest.mark.parametrize("length, is_cut", [(10_000, False), (50_000, True)])
def test_attachment_is_read_whole_or_reported(tmp_path, length, is_cut):
    path = tmp_path / "underlag.txt"
    path.write_text("a" * (length - 6) + "OMEGA7", encoding="utf-8")
    meta = SimpleNamespace(filename=path.name, filepath=str(path))
    text, omitted = forensic_handler._extract_attachment_text(_mail(attachments=[meta]))
    assert ("OMEGA7" in text) is not is_cut
    assert (omitted > 0) is is_cut
    assert text.endswith("[SLUT PÅ BILAGAN]")


def _handle(config, side_effect=None):
    with patch("forensic_handler.handle_forensic_query", side_effect=side_effect), \
         patch("smtp_client.send_email") as send:
        handlers._handle_forensic_mail(_mail(), config, dry_run=False)
    return send


def test_answered_mail_is_marked_sent(database, config):
    send = _handle(config)
    assert _status() == state.STATUS_SENT
    send.assert_not_called()


def test_failed_mail_is_flagged_and_reported_without_content(database, config):
    send = _handle(config, side_effect=OSError("smtp nere"))
    assert _status() == state.STATUS_FLAGGED
    assert "Vad säger lagen" not in send.call_args.kwargs["body"]


def test_interrupted_mail_stays_new_and_is_retried(database, config):
    with pytest.raises(SystemExit):
        _handle(config, side_effect=SystemExit(0))
    assert _status() == state.STATUS_NEW

    with patch("forensic_handler.handle_forensic_query") as query:
        handlers.retry_unfinished_forensic_mails(config)
    query.assert_called_once()
    assert _status() == state.STATUS_SENT


def test_no_retry_when_sender_is_removed(database, config, monkeypatch):
    with pytest.raises(SystemExit):
        _handle(config, side_effect=SystemExit(0))
    monkeypatch.setenv("FORENSIC_SENDER", "annan@example.com")

    with patch("forensic_handler.handle_forensic_query") as query:
        handlers.retry_unfinished_forensic_mails(config)
    query.assert_not_called()
    assert _status() == state.STATUS_FLAGGED


@pytest.mark.parametrize("run", [forensic_handler._run_rag_query, forensic_handler._run_rag_sources])
def test_search_excludes_case_material(run):
    done = SimpleNamespace(returncode=0, stdout="svar", stderr="")
    with patch("subprocess.run", return_value=done) as process:
        run("Vad säger lagen?")
    assert "--exclude-confidential" in process.call_args.args[0]


def test_reply_does_not_claim_attachment_is_discarded():
    reply = forensic_handler._format_reply("fråga", "svar", "", has_attachment=True)
    assert "lagras ej" not in reply
    assert "sparas med mailet" in reply

