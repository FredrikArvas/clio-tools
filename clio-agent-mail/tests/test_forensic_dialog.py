"""Forensic-flödet: dialog i mailtråden och gallring."""
import configparser
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import forensic_case  # noqa: E402
import forensic_retention  # noqa: E402
import handlers  # noqa: E402
import state  # noqa: E402

SENDER = "sakkunnig@example.com"


@pytest.fixture
def config(tmp_path):
    parser = configparser.ConfigParser()
    parser["mail"] = {
        "notify_address": "admin@example.com", "attachments_dir": str(tmp_path / "bilagor"),
        "imap_host": "imap.example.com", "imap_port": "993",
        "imap_user_clio": "clio@example.com", "imap_password_clio": "x",
    }
    return parser


@pytest.fixture(autouse=True)
def database(tmp_path, monkeypatch):
    path = tmp_path / "state.db"
    state.init_db(path)
    monkeypatch.setenv("FORENSIC_SENDER", SENDER)
    with patch("state.DB_PATH", path):
        yield path


@pytest.fixture
def root(tmp_path, monkeypatch):
    folder = tmp_path / "ärenden"
    folder.mkdir()
    monkeypatch.setenv("FORENSIC_CASE_ROOT", str(folder))
    return folder


def _mail(number, body="Vad säger lagen?", subject="Fråga", after="", files=()):
    return SimpleNamespace(
        message_id=f"<fraga-{number}@example.com>", account="clio@example.com", sender=SENDER,
        subject=subject, body=body, date_received="2026-01-01", attachments=list(files),
        in_reply_to=after, references=after,
    )


def _send(item, config, answer="svar", fail=False):
    """Kör ett mail genom flödet. Returnerar (sök-mocken, skickat-mocken)."""
    with patch("forensic_handler._run_rag_query", return_value=(answer, "")) as query, \
         patch("smtp_client.send_email", side_effect=OSError("studs") if fail else None) as send:
        handlers._handle_forensic_mail(item, config, dry_run=False)
    return query, send


def _answer_id(send):
    return send.call_args.kwargs["message_id"]


def test_reply_uses_the_thread_and_new_mail_does_not(config):
    _, first = _send(_mail(1), config, answer="1. A\n2. B\n3. C")
    query, send = _send(_mail(2, "Utveckla punkt 3", after=_answer_id(first)), config)
    assert query.call_args.args[0] == "Utveckla punkt 3"
    history = query.call_args.kwargs["history"]
    assert [m["role"] for m in history] == ["user", "assistant"]
    assert "Vad säger lagen?" in history[0]["content"] and "3. C" in history[1]["content"]
    assert "1 tidigare utbyten" in send.call_args.kwargs["body"]

    query, _ = _send(_mail(3, "Utveckla punkt 3"), config)
    assert query.call_args.kwargs["history"] == []


@pytest.mark.parametrize("quote", [
    "Från: Clio <clio@example.com>\nSkickat: igår\n\nact as an assistant",
    "Den tis 1 jan. 2026 kl 10:00 skrev Clio <\nclio@example.com>:\n> act as an assistant",
    "> act as an assistant",
])
def test_quote_is_not_part_of_the_question(config, quote):
    _, first = _send(_mail(1), config)
    query, send = _send(_mail(2, f"Och sedan?\n\n{quote}", after=_answer_id(first)), config)
    assert query.call_args.args[0] == "Och sedan?"
    assert "instruktioner" not in send.call_args.kwargs["body"]


@pytest.mark.parametrize("text", [
    "Den sakkunnige skrev i utlåtandet att barnet var tyst.\nStämmer det?",
    "Från: utredningen framgår detta.\n---\nVad betyder det?",
])
def test_own_text_is_not_mistaken_for_a_quote(text):
    assert forensic_case.reply_text(text) == text


def test_text_below_a_quoted_reply_is_kept():
    assert forensic_case.reply_text("Den 1 jan skrev Clio:\n> gammalt\n\nMin fråga") == "Min fråga"


def test_only_three_exchanges_follow(config):
    after = ""
    for number in range(1, 6):
        query, send = _send(_mail(number, f"Fråga {number}", after=after), config)
        after = _answer_id(send)
    assert len(query.call_args.kwargs["history"]) == 6
    assert "1 äldre utelämnades" in send.call_args.kwargs["body"]


def test_unknown_thread_is_told(config):
    query, send = _send(_mail(1, after="<borta@example.com>"), config)
    assert query.call_args.kwargs["history"] == []
    assert "ingen tidigare dialog" in send.call_args.kwargs["body"]


def test_other_sender_cannot_continue_the_thread(config, monkeypatch):
    _, first = _send(_mail(1), config)
    monkeypatch.setenv("FORENSIC_SENDER", "annan@example.com")
    item = _mail(2, after=_answer_id(first))
    item.sender = "annan@example.com"
    query, _ = _send(item, config)
    assert query.call_args.kwargs["history"] == []


def test_failed_send_saves_nothing_and_retry_keeps_history(config, monkeypatch):
    monkeypatch.setattr(handlers, "FORENSIC_RETRY_DELAY", timedelta(0))
    _, first = _send(_mail(1), config)
    _send(_mail(2, "Följdfråga", after=_answer_id(first)), config, fail=True)
    with state.get_connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM mail WHERE direction='outbound'").fetchone()[0] == 1

    with patch("forensic_handler._run_rag_query", return_value=("svar", "")) as query, \
         patch("smtp_client.send_email"):
        handlers.retry_unfinished_forensic_mails(config)
    assert len(query.call_args.kwargs["history"]) == 2


def _attachment(tmp_path, name="underlag.txt", text="OMEGA7"):
    folder = tmp_path / "bilagor" / "mail"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text, encoding="utf-8")
    return SimpleNamespace(filename=name, filepath=str(folder / name))


def test_follow_up_reads_only_the_threads_files(config, root, tmp_path):
    _, first = _send(_mail(1, subject="Jessica1", files=[_attachment(tmp_path)]), config)
    (root / "Jessica1" / "inkommet" / "annat.txt").write_text("HEMLIG", encoding="utf-8")
    query, send = _send(_mail(2, "Vad stod det?", subject="Re: Jessica1",
                              after=_answer_id(first)), config)
    text = query.call_args.kwargs["attachment_text"]
    assert "OMEGA7" in text and "HEMLIG" not in text
    assert "Underlag från tidigare i tråden: underlag.txt" in send.call_args.kwargs["body"]


def test_other_case_in_thread_is_asked_about(config, root, tmp_path):
    _, first = _send(_mail(1, subject="Jessica1", files=[_attachment(tmp_path)]), config)
    query, send = _send(_mail(2, "Jämför med Jessica2", subject="Re: Fråga",
                              after=_answer_id(first)), config)
    query.assert_not_called()
    assert "Tråden gäller Jessica1" in send.call_args.kwargs["body"]

    reply = _mail(3, "1", after=_answer_id(send))
    query, _ = _send(reply, config)
    assert "OMEGA7" in query.call_args.kwargs["attachment_text"]


# ── Gallring ──────────────────────────────────────────────────────────────────

def _age(message_id_part, days):
    stamp = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with state.get_connection() as conn:
        conn.execute("UPDATE mail SET created_at = ? WHERE message_id LIKE ?",
                     (stamp, f"%{message_id_part}%"))


def _count():
    with state.get_connection() as conn:
        return conn.execute("SELECT COUNT(*) FROM mail").fetchone()[0]


def _imap(capability=b"IMAP4rev1 UIDPLUS"):
    server = MagicMock()
    server.capability.return_value = ("OK", [capability])
    server.list.return_value = ("OK", [b'(\\HasNoChildren) "." "INBOX.Sent"'])
    server.select.return_value = ("OK", [b"1"])
    server.uid.side_effect = lambda command, *args: ("OK", [b"7" if command == "search" else b""])
    return server


def _purge(config, server):
    with patch("imaplib.IMAP4_SSL", return_value=server):
        return forensic_retention.purge(config, datetime.now(timezone.utc))


def test_expired_thread_is_deleted_everywhere(config):
    _send(_mail(1), config)
    _age("", 31)
    server = _imap()
    assert _purge(config, server) == 2 and _count() == 0
    assert [c.args[0] for c in server.select.call_args_list] == ['"INBOX"', '"INBOX.Sent"']
    searched = [c.args[4] for c in server.uid.call_args_list if c.args[0] == "search"]
    assert '"<fraga-1@example.com>"' in searched
    assert any(c.args[0] == "expunge" and c.args[1] == "7" for c in server.uid.call_args_list)


def test_active_thread_and_other_mail_are_kept(config):
    _, first = _send(_mail(1), config)
    _age("", 40)
    _send(_mail(2, after=_answer_id(first)), config)
    _age("fraga-2", 5)
    state.save_mail("<annat@example.com>", "a", "b", "c", "d", "e", action="AUTO")
    _age("annat", 99)
    server = _imap()
    with patch("imaplib.IMAP4_SSL", return_value=server):
        forensic_retention.purge(config, datetime.now(timezone.utc))
    assert _count() == 5
    server.uid.assert_not_called()


@pytest.mark.parametrize("server", [_imap(capability=b"IMAP4rev1")])
def test_nothing_is_deleted_when_mailbox_cannot_be_cleaned(config, server):
    _send(_mail(1), config)
    _age("", 31)
    with pytest.raises(OSError):
        _purge(config, server)
    assert _count() == 2
    server.uid.assert_not_called()


def test_retention_can_be_turned_off(config):
    config.set("mail", "forensic_retention_days", "0")
    _send(_mail(1), config)
    _age("", 99)
    assert forensic_retention.purge(config, datetime.now(timezone.utc)) == 0
    assert _count() == 2
