"""
forensic_retention.py — gallring av forensic-tjänstens frågor och svar.

En tråd raderas när dess senaste mail är äldre än gränsen (forensic_retention_days,
förval 30; 0 stänger av). Raderingen är permanent och omfattar raderna i state.db,
mailen i clio@:s inkorg och Skickat samt eventuella bilagor som ligger kvar.
Ärendemapparna rörs inte.
"""
from __future__ import annotations

import imaplib
import logging
import re
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import state

logger = logging.getLogger("clio-mail.forensic")

ACCOUNT = "clio"
DEFAULT_DAYS = 30
RUN_INTERVAL = timedelta(days=1)
SENT_CANDIDATES = ("Sent", "INBOX.Sent", "Sent Messages", "Skickat")
# Bara riktiga Message-ID: en tom eller kort söksträng skulle träffa andra mail
_MESSAGE_ID = re.compile(r'<[^<>"\\\s]+@[^<>"\\\s]+>')

_last_run: datetime | None = None


def run_if_due(config, dry_run: bool = False):
    """Gallrar högst en gång per dygn. Fel loggas och tas om nästa dygn."""
    global _last_run
    now = datetime.now(timezone.utc)
    if dry_run or (_last_run and now - _last_run < RUN_INTERVAL):
        return
    _last_run = now
    try:
        purge(config, now)
    except Exception as error:
        logger.error(f"[forensic] Gallringen misslyckades: {error}")


def purge(config, now: datetime) -> int:
    """Raderar utgångna trådar och returnerar antalet rader."""
    days = int(config.get("mail", "forensic_retention_days", fallback=str(DEFAULT_DAYS)))
    if days <= 0:
        return 0
    rows = state.get_expired_forensic_mails(now - timedelta(days=days))
    if not rows:
        return 0
    message_ids = [r["message_id"] for r in rows]
    searchable = message_ids + [r["case_question_id"] for r in rows if r["case_question_id"]]
    # Raderna tas bort sist: går brevlådan inte att nå finns underlaget kvar till nästa försök
    mails = _delete_from_mailbox(config, [i for i in searchable if _MESSAGE_ID.fullmatch(i)])
    _delete_server_copies(config, message_ids)
    state.delete_mails(message_ids)
    logger.info(f"[forensic] Gallrat: {len(message_ids)} rader i state.db, {mails} mail i brevlådan")
    return len(message_ids)


def _check(response, step: str):
    status, data = response
    if status != "OK":
        raise OSError(f"IMAP {step}: {status}")
    return data


def _sent_folder(connection) -> str:
    folders = [item.decode().split('"."')[-1].strip().strip('"')
               for item in _check(connection.list(), "list") if isinstance(item, bytes)]
    for candidate in SENT_CANDIDATES:
        for folder in folders:
            if folder.lower() == candidate.lower():
                return folder
    raise OSError(f"Skickat-mappen hittades inte bland: {folders}")


def _delete_from_mailbox(config, message_ids: list[str]) -> int:
    """Raderar mailen själva och mail som svarar på dem, i inkorg och Skickat."""
    connection = imaplib.IMAP4_SSL(
        config.get("mail", "imap_host"), int(config.get("mail", "imap_port")), timeout=60)
    try:
        connection.login(config.get("mail", f"imap_user_{ACCOUNT}"),
                         config.get("mail", f"imap_password_{ACCOUNT}"))
        # Utan UIDPLUS skulle expunge även ta bort mail som någon annan markerat
        if "UIDPLUS" not in _check(connection.capability(), "capability")[0].decode().upper():
            raise OSError("Servern saknar UIDPLUS, inget raderas")
        total = 0
        for folder in ("INBOX", _sent_folder(connection)):
            total += _delete_from_folder(connection, folder, message_ids)
        return total
    finally:
        connection.logout()


def _delete_from_folder(connection, folder: str, message_ids: list[str]) -> int:
    _check(connection.select(f'"{folder}"'), f"select {folder}")
    found: set[bytes] = set()
    for message_id in message_ids:
        for header in ("Message-ID", "In-Reply-To"):
            data = _check(connection.uid("search", None, "HEADER", header, f'"{message_id}"'),
                          "search")
            found.update(data[0].split() if data and data[0] else [])
    if found:
        uids = b",".join(sorted(found, key=int)).decode()
        _check(connection.uid("store", uids, "+FLAGS", r"(\Deleted)"), "store")
        _check(connection.uid("expunge", uids), "expunge")
    return len(found)


def _delete_server_copies(config, message_ids: list[str]):
    """Bilagor som ligger kvar, t.ex. när en ärendefråga aldrig besvarades."""
    root = Path(config.get("mail", "attachments_dir", fallback="attachments"))
    if not root.is_absolute():
        root = Path(__file__).parent / root
    if not root.is_dir():
        return
    # Mappnamnen slutar med samma 12 tecken som imap_client bygger ur Message-ID
    short_ids = {re.sub(r"[^a-zA-Z0-9]", "", m)[-12:] for m in message_ids}
    short_ids = {s for s in short_ids if len(s) == 12}
    for folder in root.iterdir():
        if folder.is_dir() and any(re.search(rf"_{s}(_\d+)?$", folder.name) for s in short_ids):
            shutil.rmtree(folder)
