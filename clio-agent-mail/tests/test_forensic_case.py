"""Ärendemappar och OCR i forensic-flödet."""
import configparser
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import attachments  # noqa: E402
import forensic_case  # noqa: E402
import forensic_handler  # noqa: E402
import handlers  # noqa: E402
import state  # noqa: E402

SENDER = "sakkunnig@example.com"


@pytest.fixture
def root(tmp_path, monkeypatch):
    folder = tmp_path / "arenden"
    (folder / "Jessica1").mkdir(parents=True)
    (folder / "Jessica3").mkdir()
    monkeypatch.setenv("FORENSIC_CASE_ROOT", str(folder))
    monkeypatch.delenv("FORENSIC_CASE_PREFIX", raising=False)
    return folder


@pytest.fixture
def database(tmp_path, monkeypatch):
    path = tmp_path / "state.db"
    state.init_db(path)
    monkeypatch.setenv("FORENSIC_SENDER", SENDER)
    with patch("state.DB_PATH", path):
        yield path


@pytest.fixture
def config(tmp_path):
    parser = configparser.ConfigParser()
    parser["mail"] = {"notify_address": "admin@example.com",
                      "attachments_dir": str(tmp_path / "bilagor")}
    return parser


def _mail(tmp_path, subject="Fråga", body="Vad står det?", message_id="<ett@example.com>",
          files=("underlag.txt",), **extra):
    metas = []
    folder = tmp_path / "bilagor" / "".join(c for c in message_id if c.isalnum())[-12:]
    for name in files:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text("OMEGA7", encoding="utf-8")
        metas.append(SimpleNamespace(filename=name, filepath=str(folder / name)))
    return SimpleNamespace(
        message_id=message_id, account="clio@example.com", sender=SENDER, subject=subject,
        body=body, date_received="2026-01-01", attachments=metas, **extra)


def _status(message_id):
    with state.get_connection() as conn:
        return conn.execute("SELECT status FROM mail WHERE message_id = ?",
                            (message_id,)).fetchone()[0]


@pytest.mark.parametrize("subject, body, expected", [
    ("Jessica3", "", 3),
    ("Fråga om jessica 3", "", 3),
    ("Fråga", "Gäller Jessica3.", 3),
    ("Fråga", "Hälsningar\n--\nJessica3", None),
    ("Fråga", "Hej\n> Jessica3", None),
    ("Jessica1", "och Jessica3", None),
    ("Fråga", "Jessica 3 dagar i veckan", None),
])
def test_case_number_in_mail(subject, body, expected):
    assert forensic_case.case_in_mail(subject, body) == expected


@pytest.mark.parametrize("body, expected", [
    ("3", 3), ("Jessica3.", 3), ("Nytt, 4\n\nHälsningar", 4),
    ("Jag vet inte", None), ("> 3", None), ("Ring 070 123", None),
])
def test_case_number_in_answer(body, expected):
    assert forensic_case.case_in_answer(body) == expected


@pytest.mark.parametrize("number, expected", [(1, True), (4, True), (2, False), (33, False)])
def test_only_existing_or_next_case_is_accepted(root, number, expected):
    assert forensic_case.is_expected_case(root, number) is expected


def test_store_writes_transcript_and_never_overwrites(root, tmp_path):
    first = _mail(tmp_path, files=("dom.pdf", "CLAUDE.md")).attachments
    transcripts = {first[0].filepath: ("[Sida 1]\nOMEGA7", [1])}
    saved = forensic_case.store(root, 3, first, transcripts)
    assert saved == ["dom.pdf", "dom_OCR.md", "bifogad_CLAUDE.md"]
    inbox = root / "Jessica3" / "inkommet"
    assert "kontrollera tal" in (inbox / "dom_OCR.md").read_text(encoding="utf-8")

    assert forensic_case.store(root, 3, first, transcripts) == saved      # omförsök
    Path(first[0].filepath).write_text("ANNAN", encoding="utf-8")
    assert forensic_case.store(root, 3, first[:1], {})[0] == "dom_2.pdf"
    assert (inbox / "dom.pdf").read_text(encoding="utf-8") == "OMEGA7"


def test_missing_root_fails_instead_of_creating_it(tmp_path):
    with pytest.raises(OSError):
        forensic_case.store(tmp_path / "saknas", 1, [], {})


def _answer(item, config, **kwargs):
    with patch("forensic_handler._run_rag_query", return_value="svar"), \
         patch("forensic_handler._run_rag_sources", return_value=""), \
         patch("smtp_client.send_email") as send:
        handlers._handle_forensic_mail(item, config, dry_run=False)
    return send


def test_known_case_stores_and_removes_server_copy(root, database, config, tmp_path):
    item = _mail(tmp_path, subject="Jessica3")
    send = _answer(item, config)
    assert (root / "Jessica3" / "inkommet" / "underlag.txt").exists()
    assert not Path(item.attachments[0].filepath).exists()
    assert "Sparat i Jessica3/inkommet" in send.call_args.kwargs["body"]
    assert _status(item.message_id) == state.STATUS_SENT


@pytest.mark.parametrize("subject", ["Fråga", "Jessica33"])
def test_unclear_case_asks_and_waits(root, database, config, tmp_path, subject):
    item = _mail(tmp_path, subject=subject)
    send = _answer(item, config)
    assert _status(item.message_id) == state.STATUS_CASE
    assert "Jessica3" in send.call_args.kwargs["body"]
    assert Path(item.attachments[0].filepath).exists()
    assert not (root / "Jessica3" / "inkommet").exists()


def test_reply_with_number_completes_the_waiting_mail(root, database, config, tmp_path):
    item = _mail(tmp_path)
    question_id = _answer(item, config).call_args.kwargs["message_id"]

    reply = _mail(tmp_path, body="3\n", message_id="<svar@example.com>", files=(),
                  in_reply_to=question_id, references="")
    send = _answer(reply, config)
    assert (root / "Jessica3" / "inkommet" / "underlag.txt").exists()
    assert send.call_count == 1
    assert "Vad står det?" in send.call_args.kwargs["body"]
    assert _status(item.message_id) == _status(reply.message_id) == state.STATUS_SENT


def test_reply_without_number_is_asked_again(root, database, config, tmp_path):
    item = _mail(tmp_path)
    question_id = _answer(item, config).call_args.kwargs["message_id"]
    reply = _mail(tmp_path, body="Vet inte", message_id="<svar@example.com>", files=(),
                  in_reply_to=question_id, references="")
    send = _answer(reply, config)
    assert "nummer" in send.call_args.kwargs["body"]
    assert _status(item.message_id) == state.STATUS_CASE


def test_mail_without_attachment_needs_no_case(root, database, config, tmp_path):
    item = _mail(tmp_path, files=())
    _answer(item, config)
    assert _status(item.message_id) == state.STATUS_SENT


def _scanned_pdf(tmp_path):
    fitz = pytest.importorskip("fitz")
    pytest.importorskip("pdfplumber")
    document = fitz.open()
    document.new_page()
    document.save(tmp_path / "skannad.pdf")
    return tmp_path / "skannad.pdf"


def test_scanned_page_is_interpreted_and_marked(tmp_path):
    path = _scanned_pdf(tmp_path)
    done = SimpleNamespace(stdout="OMEGA7 tolkad text, tillräckligt lång".encode())
    with patch("attachments.subprocess.run", return_value=done):
        result = attachments.extract(path, limit=None, ocr=True)
    assert result.ocr_pages == [1] and result.warning is None
    assert result.text.startswith("[Sida 1]\nOMEGA7")
    reading = forensic_handler.AttachmentReading(interpreted=["skannad.pdf: sida 1"])
    assert "Kontrollera tal" in forensic_handler._format_reply("f", "s", "", reading=reading)


def test_page_with_only_stray_characters_is_reported_as_unread(tmp_path):
    path = _scanned_pdf(tmp_path)
    with patch("attachments.subprocess.run", return_value=SimpleNamespace(stdout=b"~i.")):
        result = attachments.extract(path, limit=None, ocr=True)
    assert result.ocr_pages == [] and "sida 1 av 1" in result.warning


def test_failed_ocr_is_reported_as_unread(tmp_path):
    path = _scanned_pdf(tmp_path)
    error = subprocess.TimeoutExpired("tesseract", 1)
    with patch("attachments.subprocess.run", side_effect=error):
        result = attachments.extract(path, limit=None, ocr=True)
    assert result.ocr_pages == [] and "sida 1 av 1" in result.warning
