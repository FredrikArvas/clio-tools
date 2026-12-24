"""
notify.py
Statusmail för research-pipeline v2 (B12): vid start, vid ready_for_human (Word bifogad)
och vid needs_human / paused_limit. Inga mail per steg, och bara till Fredrik (D6).

Mailet skickas via clio-agent-mail (smtp_client.send_email) i en egen Python-process, så att
clio-agent-mails .env (som bland annat innehåller ANTHROPIC_API_KEY) aldrig laddas in i
pipelinens process och därmed aldrig kan följa med till `claude -p`.

Environment:
    CLIO_RESEARCH_MAIL      0 stänger av mailen (tester, provkörningar)
    CLIO_RESEARCH_MAIL_TO   mottagare (standard fredrik@arvas.se)
    CLIO_MAIL_DIR           katalogen med clio-agent-mail (standard: repots, annars
                            ~/19.0/clio-tools/clio-agent-mail där clio.config finns)

Ett misslyckat mail loggas och stoppar aldrig körningen.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).parent))

from claude_runner import build_env  # noqa: E402
from contact import redact  # noqa: E402

__version__ = "1.0.0"

RECIPIENT = "fredrik@arvas.se"
SENDER_ACCOUNT = "clio"
TIMEOUT_S = 120
SUBJECT_PREFIX = "[clio-research]"

_SCRIPT = r"""
import configparser, json, os, sys
from pathlib import Path
job = json.loads(os.environ["CLIO_MAIL_JOB"])
base = Path(".").resolve()
try:
    from dotenv import load_dotenv
    load_dotenv(base.parent / ".env")
    load_dotenv(base / ".env", override=True)
except ImportError:
    pass
sys.path.insert(0, str(base))
from smtp_client import send_email
config = configparser.ConfigParser(interpolation=None)
config.read("clio.config", encoding="utf-8")
for key in config.get("mail", "accounts").split(","):
    key = key.strip()
    val = os.environ.get(f"IMAP_PASSWORD_{key.upper()}")
    if val:
        config.set("mail", f"imap_password_{key}", val)
send_email(config=config, from_account_key=job["sender"], to_addr=job["to"], subject=job["subject"],
           body=job["body"], attachments=job["attachments"])
print("skickat")
"""

log = logging.getLogger(__name__)


def mail_dir() -> Path | None:
    candidates = []
    if os.environ.get("CLIO_MAIL_DIR"):
        candidates.append(Path(os.environ["CLIO_MAIL_DIR"]))
    candidates += [Path(__file__).resolve().parent.parent / "clio-agent-mail",
                   Path.home() / "19.0" / "clio-tools" / "clio-agent-mail"]
    return next((d for d in candidates if (d / "clio.config").exists() and (d / "smtp_client.py").exists()), None)


def enabled() -> bool:
    return os.environ.get("CLIO_RESEARCH_MAIL", "1") != "0"


def send_status(subject: str, body: str, attachments: list[Path] | None = None,
                runner: Callable = subprocess.run) -> bool:
    """Skicka ett statusmail. True om det gick iväg. Kastar aldrig."""
    if not enabled():
        log.info("Mail avstängt (CLIO_RESEARCH_MAIL=0): %s", subject)
        return False
    directory = mail_dir()
    if directory is None:
        log.warning("clio-agent-mail med clio.config hittades inte; mail ej skickat: %s", subject)
        return False
    job = {"sender": SENDER_ACCOUNT, "to": os.environ.get("CLIO_RESEARCH_MAIL_TO", RECIPIENT),
           "subject": f"{SUBJECT_PREFIX} {subject}", "body": redact(body),
           "attachments": [str(a) for a in attachments or [] if Path(a).exists()]}
    env = build_env()
    env["CLIO_MAIL_JOB"] = json.dumps(job, ensure_ascii=False)
    try:
        done = runner([sys.executable, "-c", _SCRIPT], cwd=str(directory), env=env, capture_output=True,
                      text=True, encoding="utf-8", timeout=TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("Mail misslyckades (%s): %s", subject, exc)
        return False
    if done.returncode != 0:
        log.warning("Mail misslyckades (%s): %s", subject, redact((done.stderr or "")[-400:]))
        return False
    log.info("Mail skickat: %s", subject)
    return True
