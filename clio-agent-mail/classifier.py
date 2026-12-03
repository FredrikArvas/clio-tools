"""
classifier.py — regelmotor för clio-agent-mail

Klassificerar inkommande mail baserat på:
  - konto (clio@ / info@)
  - avsändare (vitlistad / ej vitlistad)
  - ämneskod ([CLIO-AUTO] / [CLIO-DRAFT] / ingen)

Säkerhetsmodell: vitlista + ämneskod är två oberoende lager.
En ej vitlistad avsändare med rätt ämneskod får ändå bara standardsvar.
"""
import re
from dataclasses import dataclass

from clio_core.utils import t, set_language
import state as _state

CODE_AUTO  = "[CLIO-AUTO]"
CODE_DRAFT = "[CLIO-DRAFT]"
CODE_OBIT  = "[clio-obit]"   # case-insensitive match used below

ACTION_AUTO_SEND         = "AUTO_SEND"
ACTION_SEND_FOR_APPROVAL = "SEND_FOR_APPROVAL"
ACTION_STANDARD_REPLY    = "STANDARD_REPLY"
ACTION_FAQ_CHECK         = "FAQ_CHECK"
ACTION_SELF_QUERY        = "SELF_QUERY"
ACTION_OBIT_IMPORT       = "OBIT_IMPORT"
ACTION_INTERVIEW         = "INTERVIEW"
ACTION_JUBILEUM_HISTORIA  = "JUBILEUM_HISTORIA"
ACTION_IGNORE            = "IGNORE"

# Adressmönster som alltid ignoreras (bounces, auto-replies, system-mail)
_IGNORE_PATTERNS = (
    "mailer-daemon",
    "postmaster",
    "no-reply",
    "noreply",
    "do-not-reply",
    "donotreply",
    "auto-reply",
    "autoreply",
)


def _get_own_addresses(config) -> set:
    """Returnerar alla egna imap_user_*-adresser från config — används för loopskydd."""
    own = set()
    for key in [a.strip() for a in config.get("mail", "accounts", fallback="clio").split(",") if a.strip()]:
        user = config.get("mail", f"imap_user_{key}", fallback="").lower().strip()
        if user:
            own.add(user)
    return own


@dataclass
class Classification:
    action: str
    reason: str
    account_key: str  # "clio" eller "info"


def extract_sender_email(sender: str) -> str:
    """Extraherar e-postadress ur 'Visningsnamn <adress>' eller bara 'adress'."""
    match = re.search(r"<([^>]+)>", sender)
    if match:
        return match.group(1).strip().lower()
    return sender.strip().lower()


def _resolve_account_key(account: str, config) -> str:
    """Mappar mottagar-adress till account_key via accounts-listan i config."""
    accounts_raw = config.get("mail", "accounts", fallback="clio")
    account_keys = [a.strip() for a in accounts_raw.split(",") if a.strip()]
    account_lower = account.lower()
    for key in account_keys:
        user = config.get("mail", f"imap_user_{key}", fallback="").lower()
        if user and user in account_lower:
            return key
    return account_keys[0] if account_keys else "clio"


def _get_permission(sender_email: str, account_key: str, config) -> str:
    """
    Slår upp avsändarens behörighetsnivå för det aktuella kontot via clio-access.
    Returnerar: "admin" | "write" | "coded" | "whitelisted" | "denied"
    """
    import sys
    from pathlib import Path
    # Lägg till clio-access i sys.path om det inte redan finns
    _access_path = str(Path(__file__).parent.parent)
    if _access_path not in sys.path:
        sys.path.insert(0, _access_path)

    from clio_access import AccessManager
    am = AccessManager.from_config(config)
    return am.get_level({"email": sender_email}, scope=account_key)


def _get_active_interview_by_thread(mail_item) -> dict | None:
    """
    Returnerar aktiv intervjusession om mailets tråd matchar — annars None.
    Kollar både thread_id och in_reply_to mot interview_sessions.thread_id.
    """
    thread_id   = getattr(mail_item, "thread_id", None)
    in_reply_to = getattr(mail_item, "in_reply_to", None)
    return (
        _state.get_interview_by_thread(thread_id) or
        _state.get_interview_by_thread(in_reply_to)
    )


def classify(mail_item, whitelist: set, config) -> Classification:
    """
    Regelmotor — returnerar Classification med action, reason och account_key.

    mail_item : MailItem
    whitelist : set av lowercase e-postadresser
    config    : ConfigParser med [mail]-sektion

    Behörighetsmodell (Sprint 2):
      admin   → SELF_QUERY (alla kommandon, alla konton)
      write   → SELF_QUERY på tillåtna konton
      coded   → AUTO_SEND med kontextmedveten flagg
      övriga  → vitlista-first som tidigare

    Intervju-routing (Sprint 3):
      Baseras uteslutande på tråd-ID — inte på avsändarens e-post.
      Det förhindrar att nya uppgifter från admins fastnar i intervjuflödet.
    """
    info_account = config.get("mail", "imap_user_info", fallback="").lower()
    account = mail_item.account.lower()
    account_key = _resolve_account_key(account, config)
    sender_email = extract_sender_email(mail_item.sender)

    # ── info@ → moderationsflöde (Fredrik godkänner alla svar) ────────────────
    sender_lower_early = extract_sender_email(mail_item.sender).lower()
    if info_account and account == info_account:
        if any(pat in sender_lower_early for pat in _IGNORE_PATTERNS):
            return Classification(
                action=ACTION_IGNORE,
                reason="Bounce/system-mail på info@ — ignoreras",
                account_key="info",
            )
        if sender_lower_early in _get_own_addresses(config):
            return Classification(
                action=ACTION_IGNORE,
                reason="Eget konto på info@ — ignoreras för att förhindra svarsloop",
                account_key="info",
            )
        return Classification(
            action=ACTION_SEND_FOR_APPROVAL,
            reason="info@ — alla svar modereras av Fredrik",
            account_key="info",
        )

    # ── Bounce/system-mail — ignoreras alltid ───────────────────────────────
    sender_lower = sender_email.lower()
    if any(pat in sender_lower for pat in _IGNORE_PATTERNS):
        return Classification(
            action=ACTION_IGNORE,
            reason="Bounce/system-mail — ignoreras",
            account_key=account_key,
        )

    # ── Egna konton — ignoreras för att förhindra svarsloopar ───────────────
    if sender_lower in _get_own_addresses(config):
        return Classification(
            action=ACTION_IGNORE,
            reason="Eget konto — ignoreras för att förhindra svarsloop",
            account_key=account_key,
        )


    # ── historia@ → jubileum-historieflöde (gäller alla avsändare, alltid) ──
    if account_key == "historia":
        return Classification(
            action=ACTION_JUBILEUM_HISTORIA,
            reason="historia@-konto — jubileum-historieflöde",
            account_key=account_key,
        )

    # ── [clio-obit] — prioriteras före behörighetscheck (gäller alla avsändare) ──
    subject_early = mail_item.subject or ""
    if CODE_OBIT.lower() in subject_early.lower():
        obit_attached = any(
            getattr(a, "filename", "").lower().endswith((".csv", ".xlsx"))
            for a in getattr(mail_item, "attachments", [])
        )
        if obit_attached:
            return Classification(
                action=ACTION_OBIT_IMPORT,
                reason="[clio-obit] subject with watchlist attachment",
                account_key=account_key,
            )

    # ── Aktiv intervjusession via tråd-ID (gäller alla avsändare) ───────────
    # Matchar på thread_id/in_reply_to — INTE på e-postadress.
    # Garanterar att uppgiftsmail från admins inte fastnar i intervjuflödet.
    if _get_active_interview_by_thread(mail_item):
        return Classification(
            action=ACTION_INTERVIEW,
            reason="Active interview session (thread match)",
            account_key=account_key,
        )

    # ── Behörighetscheck ─────────────────────────────────────────────────────
    perm = _get_permission(sender_email, account_key, config)

    if perm in ("admin", "write"):
        return Classification(
            action=ACTION_SELF_QUERY,
            reason=f"Permission: {perm}",
            account_key=account_key,
        )

    if perm == "coded":
        # Kontextmedveten: behandlas som vitlistad men får #kodord-resolving
        # (handlers._handle_auto_send injicerar NCC via get_knowledge_context)
        return Classification(
            action=ACTION_AUTO_SEND,
            reason="Permission: coded",
            account_key=account_key,
        )

    # ── Vitlista-first för övriga ────────────────────────────────────────────
    if sender_email not in whitelist:
        return Classification(
            action=ACTION_STANDARD_REPLY,
            reason=t("mail_reason_not_whitelisted", sender=sender_email),
            account_key=account_key,
        )

    subject = mail_item.subject or ""

    if CODE_DRAFT in subject:
        return Classification(
            action=ACTION_SEND_FOR_APPROVAL,
            reason=t("mail_reason_draft", code=CODE_DRAFT),
            account_key=account_key,
        )

    # [clio-obit] + CSV attachment → watchlist import
    if CODE_OBIT.lower() in subject.lower():
        csv_attached = any(
            getattr(a, "filename", "").lower().endswith(".csv")
            for a in getattr(mail_item, "attachments", [])
        )
        if csv_attached:
            return Classification(
                action=ACTION_OBIT_IMPORT,
                reason="[clio-obit] subject with CSV attachment",
                account_key=account_key,
            )

    return Classification(
        action=ACTION_AUTO_SEND,
        reason=t("mail_reason_auto"),
        account_key=account_key,
    )
