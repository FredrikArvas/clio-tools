"""
mailer.py — skicka rapporten via clio-agent-mails SMTP-klient (samma väg som vigil_watchdog).

Sökvägar härleds från modulens plats, så det fungerar både på servern och i en worktree.
"""

from __future__ import annotations

import configparser
import os
import sys
from pathlib import Path

CLIO_TOOLS = Path(__file__).resolve().parent.parent
MAIL_DIR = CLIO_TOOLS / "clio-agent-mail"


def send_mail(subject: str, body: str) -> None:
    """Skickar mailet. Kastar vid fel så att anroparen kan avstå från att markera fynden som rapporterade."""
    sys.path.insert(0, str(MAIL_DIR))
    from dotenv import load_dotenv
    load_dotenv(CLIO_TOOLS / ".env")
    load_dotenv(MAIL_DIR / ".env", override=True)
    mail_account = os.environ.get("VWATCH_MAIL_ACCOUNT", "clio")
    mail_to = os.environ.get("VWATCH_MAIL_TO", "fredrik@arvas.se")

    from smtp_client import send_email

    config = configparser.ConfigParser(interpolation=None)
    config.read(str(MAIL_DIR / "clio.config"), encoding="utf-8")
    for key in config.get("mail", "accounts").split(","):
        key = key.strip()
        password = os.environ.get(f"IMAP_PASSWORD_{key.upper()}")
        if password:
            config.set("mail", f"imap_password_{key}", password)

    send_email(config=config, from_account_key=mail_account, to_addr=mail_to, subject=subject, body=body)
