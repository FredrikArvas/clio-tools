"""
handlers.py — mail-routing och svarsgenerering för clio-agent-mail

Innehåller:
  - process_mail()           — entrypoint från run_cycle, dispatchar på classifier-action
  - _handle_*                — en handler per klassificering (auto/approval/standard/faq/interview/...)
  - _send_copy / _send_info_to_fredrik / _send_flagged_notification — notifieringar till Fredrik
  - check_flagged_responses()        — läser VITLISTA/SVARTLISTA/BEHÅLL-svar
  - _process_waiting_mails()         — bearbetar WAITING-mail när avsändare blir vitlistad
  - _send_standard_for_waiting()     — skickar standardsvar vid BEHÅLL
  - _auto_process_newly_whitelisted() — scannar WAITING-mail mot aktuell vitlista

Importeras av main.py. Använder helpers.py för rena hjälpfunktioner.
"""
import json
import logging
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import state
import classifier
import forensic_case
import commands
import smtp_client
from llm import MODEL_HAIKU
import notion_data as notion_client
import faq as faq_module
import reply as reply_module
import approval as approval_module

from helpers import (
    _extract_email,
    _short,
    _quote_original,
    _get_plain_body,
    _fredrik_in_recipients,
    _resolve_fredrik_cc,
    _account_key_for,
)

logger = logging.getLogger("clio-mail")

_INTERNAL_TAGS = {"[CLIO-FLAGGAD]", "[CLIO-KOPIA]", "[CLIO-INFO]"}

# Väntan före det enda omförsöket. Tas vid nästa pollning därefter.
FORENSIC_RETRY_DELAY = timedelta(minutes=10)

# ── SSF-behörighetsmatris ──────────────────────────────────────────────────────
# Speglar reference_capgemini_contacts.md + CLAUDE.md roller.
# ROLE_ADMIN  → alla intentioner och konton
# ROLE_PO_PMO → läs + skriv + utföra, mem_ssf tillåtet
# ROLE_KODORD → enbart läs, ingen mem_ssf, ingen hög PII

_SSF_PERMISSION_MATRIX: dict = {
    "fredrik@arvas.se":            {"role": "admin",   "accounts": ["*"],     "mem_ssf": True},
    "fredrik.arvas@capgemini.com": {"role": "admin",   "accounts": ["*"],     "mem_ssf": True},
    "maria.nyberg@capgemini.com":  {"role": "po-pmo",  "accounts": ["ssf"],   "mem_ssf": True},
    "carl.lindell@capgemini.com":  {"role": "po-pmo",  "accounts": ["ssf"],   "mem_ssf": True},
    "emil.alic@capgemini.com":     {"role": "kodord",  "accounts": ["ssf"],   "mem_ssf": False},
    "elin.tann@capgemini.com":     {"role": "kodord",  "accounts": ["ssf"],   "mem_ssf": False},
}


# ── Mailhantering ─────────────────────────────────────────────────────────────

def _is_forensic_sender(mail_item) -> bool:
    """True om avsändaren är FORENSIC_SENDER (psykrag)."""
    forensic_sender = os.environ.get("FORENSIC_SENDER", "").strip().lower()
    return bool(forensic_sender) and _extract_email(mail_item.sender).lower() == forensic_sender


def _handle_forensic_mail(mail_item, config, dry_run: bool):
    """Routar mail från FORENSIC_SENDER till forensic_handler (RAG-coachen)."""
    import forensic_handler
    if not dry_run:
        state.save_mail(
            message_id=mail_item.message_id,
            account=mail_item.account,
            sender=mail_item.sender,
            subject=mail_item.subject,
            body=mail_item.body,
            date_received=mail_item.date_received,
            status=state.STATUS_NEW,
            action="FORENSIC_RAG",
            thread_id=state.resolve_thread_id(
                getattr(mail_item, "in_reply_to", ""), getattr(mail_item, "references", ""),
            ) or mail_item.message_id,
            in_reply_to=getattr(mail_item, "in_reply_to", None),
        )
        if getattr(mail_item, "skipped_attachments", None):
            state.save_skipped_attachments(mail_item.message_id, mail_item.skipped_attachments)
    # Inget finally: avbryts processen (omstart) ska mailet stå kvar som NEW
    # och tas om av retry_unfinished_forensic_mails().
    try:
        if not dry_run and _handle_case_answer(mail_item, config):
            return
        case_no = None if dry_run else _resolve_case(mail_item, config)
        if case_no == _WAITING_FOR_CASE:
            return
        forensic_handler.handle_forensic_query(
            mail_item, config, dry_run=dry_run, case_no=case_no,
        )
    except Exception as e:
        logger.error(f"[forensic] Fel vid hantering av {mail_item.message_id}: {e}", exc_info=True)
        if not dry_run:
            _handle_forensic_failure(mail_item, config)
        return
    if not dry_run:
        state.update_status(mail_item.message_id, state.STATUS_SENT)


_WAITING_FOR_CASE = -1


def _handle_case_answer(mail_item, config) -> bool:
    """
    Är mailet svar på en ärendefråga? Ta i så fall upp det väntande mailet.
    Returnerar True om mailet är förbrukat som svar.
    """
    asked = [getattr(mail_item, "in_reply_to", "") or ""]
    asked += (getattr(mail_item, "references", "") or "").split()
    waiting = state.get_mails_waiting_for_case([a.strip() for a in asked if a.strip()])
    number = forensic_case.case_in_answer(mail_item.body)
    if not waiting:
        return False
    if number is None:
        # Svar utan nummer: fråga igen, så att det väntande mailet inte glöms bort
        for mail_data in waiting:
            original = _reconstruct_mail_item(mail_data, config)
            _ask_for_case(original, config,
                          forensic_case.question_text(forensic_case.case_root(), None))
    state.update_status(mail_item.message_id, state.STATUS_SENT)
    if number is None:
        return True
    for mail_data in waiting:
        state.set_case(mail_data["message_id"], number)
        state.update_status(mail_data["message_id"], state.STATUS_NEW)
        original = _reconstruct_mail_item(mail_data, config)
        original.skipped_attachments = json.loads(mail_data.get("skipped_attachments") or "[]")
        _handle_forensic_mail(original, config, dry_run=False)
    return True


def _resolve_case(mail_item, config) -> int | None:
    """
    Ärendenumret för mailets bilagor. None om inget ärende behövs,
    _WAITING_FOR_CASE om avsändaren har fått en fråga.
    """
    root = forensic_case.case_root()
    known = state.get_case(mail_item.message_id)
    if known or not root:
        return known
    numbers = forensic_case.case_numbers(mail_item.subject, mail_item.body)
    thread_case = _thread_case(mail_item.message_id)
    if thread_case:
        if numbers - {thread_case}:
            text = forensic_case.other_case_text(thread_case, numbers - {thread_case})
            _ask_for_case(mail_item, config, text)
            return _WAITING_FOR_CASE
        state.set_case(mail_item.message_id, thread_case)
        return thread_case
    if not mail_item.attachments:
        return None
    number = numbers.pop() if len(numbers) == 1 else None
    if number is not None and forensic_case.is_expected_case(root, number):
        state.set_case(mail_item.message_id, number)
        return number
    _ask_for_case(mail_item, config, forensic_case.question_text(root, number))
    return _WAITING_FOR_CASE


def _thread_case(message_id: str) -> int | None:
    """Ärendenumret från trådens senaste besvarade fråga som hade något."""
    cases = [q["case_no"] for q, _ in state.get_forensic_exchanges(message_id) if q["case_no"]]
    return cases[-1] if cases else None


def _ask_for_case(mail_item, config, text: str):
    import forensic_handler
    sender = _extract_email(mail_item.sender)
    question_id = f"<clio-case-{uuid.uuid4()}@arvas.international>"
    smtp_client.send_email(
        config=config,
        from_account_key="clio",
        to_addr=sender,
        subject=f"Re: {mail_item.subject or 'Din bilaga'}",
        body=text,
        message_id=question_id,
        reply_to_message_id=mail_item.message_id,
        cc_addrs=forensic_handler.copy_addresses(config, sender),
        log_subject=False,
    )
    state.wait_for_case(mail_item.message_id, question_id)


def _handle_forensic_failure(mail_item, config):
    """Ett omförsök efter en stund; misslyckas även det meddelas Fredrik och avsändaren."""
    if not state.has_been_retried(mail_item.message_id):
        retry_at = datetime.now(timezone.utc) + FORENSIC_RETRY_DELAY
        state.schedule_retry(mail_item.message_id, retry_at)
        logger.warning(f"[forensic] Försöker igen {retry_at:%H:%M} UTC: {mail_item.message_id}")
        return
    state.update_status(mail_item.message_id, state.STATUS_FLAGGED)
    _send_forensic_failure_notice(mail_item, config)


def _send_forensic_failure_notice(mail_item, config):
    """Meddelar Fredrik och avsändaren att tjänsten är trasig. Inget innehåll citeras."""
    is_admin_told = _send_failure_mail(
        config,
        to_addr=config.get("mail", "notify_address"),
        subject="[CLIO-INFO] Forensic-tjänsten är trasig",
        body=(
            f"Ett mail från {mail_item.sender} ({mail_item.date_received}) "
            "kunde inte besvaras, inte heller vid ett andra försök. Mailet är flaggat.\n"
            "Avsändaren får besked om att tjänsten är trasig.\n"
            "Se journalctl -u clio-mail.service för orsaken."
        ),
    )
    # Påstå inte att Fredrik vet något om notisen inte gick iväg
    about_admin = (
        "Fredrik har fått besked om det." if is_admin_told
        else "Beskedet till Fredrik kunde inte skickas, så hör gärna av dig till Fredrik."
    )
    _send_failure_mail(
        config,
        to_addr=_extract_email(mail_item.sender),
        subject=f"Re: {mail_item.subject or 'Din förfrågan'}",
        body=(
            "Tjänsten är trasig just nu, så ditt mail kunde inte besvaras. "
            f"Vi har försökt två gånger. {about_admin}"
        ),
        reply_to_message_id=mail_item.message_id,
        log_subject=False,
    )


def _send_failure_mail(config, **mail) -> bool:
    """Skickar ett felbesked. Ett sändningsfel loggas och stoppar inte det andra beskedet."""
    try:
        smtp_client.send_email(config=config, from_account_key="clio", **mail)
        return True
    except Exception as e:
        logger.error(f"[forensic] Kunde inte skicka felnotis: {e}")
        return False


def retry_unfinished_forensic_mails(config, dry_run: bool = False):
    """
    Tar om forensic-mail som avbröts, eller som misslyckats och väntat klart.
    Anropas före pollningen, då inget mail är under behandling.
    """
    if dry_run:
        return
    for mail_data in state.get_unfinished_mails("FORENSIC_RAG"):
        mail_item = _reconstruct_mail_item(mail_data, config)
        if not _is_forensic_sender(mail_item):
            # Avsändaren har tagits bort sedan mailet kom in
            state.update_status(mail_item.message_id, state.STATUS_FLAGGED)
            continue
        mail_item.skipped_attachments = json.loads(mail_data.get("skipped_attachments") or "[]")
        logger.warning(f"[forensic] Tar om mail {mail_item.message_id}")
        _handle_forensic_mail(mail_item, config, dry_run)


def process_mail(mail_item, config, dry_run: bool = False):
    """Klassificerar och hanterar ett inkommande mail."""
    if state.is_seen(mail_item.message_id):
        logger.debug(f"Redan sett: {mail_item.message_id}")
        return

    subject = mail_item.subject or ""
    if any(tag in subject for tag in _INTERNAL_TAGS):
        logger.warning(
            f"Hoppar över internt systemmail (tag i ämnesrad): {subject[:80]}"
        )
        return

    # psykrag: mail från FORENSIC_SENDER går direkt till RAG-coachen
    if _is_forensic_sender(mail_item):
        logger.info(f"[forensic] Routar mail från {_short(mail_item.sender, 40)} till forensic_handler")
        _handle_forensic_mail(mail_item, config, dry_run)
        return

    # `help`-kommandot är öppet för alla avsändare
    import commands as cmd_module
    if cmd_module.resolve_command(subject) == "help":
        _handle_help_for_anyone(mail_item, config=config, dry_run=dry_run)
        return

    whitelist_page = config.get("mail", "whitelist_notion_page_id")
    whitelist = notion_client.get_whitelist(whitelist_page)
    clf = classifier.classify(mail_item, whitelist, config)

    logger.info(
        f"[{clf.account_key}@] {_short(mail_item.sender, 40)} → {clf.action} ({clf.reason})"
    )

    # Beräkna thread_id innan vi sparar
    thread_id = state.resolve_thread_id(
        getattr(mail_item, "in_reply_to", ""),
        getattr(mail_item, "references", ""),
    ) or mail_item.message_id

    if not dry_run:
        state.save_mail(
            message_id=mail_item.message_id,
            account=mail_item.account,
            sender=mail_item.sender,
            subject=mail_item.subject,
            body=mail_item.body,
            date_received=mail_item.date_received,
            status=state.STATUS_NEW,
            action=clf.action,
            thread_id=thread_id,
            in_reply_to=getattr(mail_item, "in_reply_to", None),
        )

    try:
        if clf.action == classifier.ACTION_INTERVIEW:
            _handle_interview(mail_item, clf, thread_id, config, dry_run)

        elif clf.action == classifier.ACTION_SELF_QUERY:
            if clf.account_key == "ssf":
                _handle_rag_query(mail_item, clf, thread_id, config, dry_run)
            else:
                _handle_self_query(mail_item, clf, config, dry_run)

        elif clf.action == classifier.ACTION_FAQ_CHECK:
            if clf.account_key == "ssf":
                _handle_rag_query(mail_item, clf, thread_id, config, dry_run)
            else:
                _handle_faq(mail_item, clf, config, dry_run)

        elif clf.action == classifier.ACTION_AUTO_SEND:
            if clf.account_key == "ssf":
                _handle_rag_query(mail_item, clf, thread_id, config, dry_run)
            else:
                _handle_auto_send(mail_item, clf, config, dry_run)

        elif clf.action == classifier.ACTION_SEND_FOR_APPROVAL:
            _handle_approval(mail_item, clf, config, dry_run)

        elif clf.action == classifier.ACTION_STANDARD_REPLY:
            _handle_standard(mail_item, clf, config, dry_run)

        elif clf.action == classifier.ACTION_OBIT_IMPORT:
            _handle_obit_import(mail_item, clf, config, dry_run)

        elif clf.action == classifier.ACTION_IGNORE:
            logger.info(f"[ignore] {mail_item.sender} — bounce/system-mail, ingen åtgärd")
            from state import update_status, STATUS_SENT
            update_status(mail_item.message_id, STATUS_SENT)

    except Exception as e:
        logger.error(f"Error handling {mail_item.message_id}: {e}", exc_info=True)


def _handle_interview(mail_item, clf, thread_id: str, config, dry_run: bool):
    """
    Fortsätter en pågående intervjusekvens.
    Hämtar hela tråd-historiken och skickar nästa fråga som reply-in-thread.
    """
    sender_email = _extract_email(mail_item.sender)
    session = state.get_active_interview(sender_email)
    if not session:
        logger.warning(f"[interview] Ingen aktiv session för {sender_email} — fallback AUTO")
        _handle_auto_send(mail_item, clf, config, dry_run)
        return

    thread_history = state.get_thread_history(thread_id)
    next_reply = reply_module.generate_interview_reply(
        mail_item, thread_history, session["system_prompt"], config
    )
    out_msg_id = f"<clio-interview-{uuid.uuid4()}@arvas.international>"

    logger.info(f"[interview] Nästa fråga genererad för {sender_email} (tråd: {thread_id[:20]}…)")
    if not dry_run:
        smtp_client.send_email(
            config=config,
            from_account_key=session["account_key"],
            to_addr=sender_email,
            subject=f"Re: {mail_item.subject}",
            body=next_reply,
            reply_to_message_id=mail_item.message_id,
            message_id=out_msg_id,
        )
        state.save_outbound_interview_reply(
            thread_id=thread_id,
            account=config.get("mail", f"imap_user_{session['account_key']}",
                               fallback=session["account_key"]),
            sender=config.get("mail", f"imap_user_{session['account_key']}",
                              fallback="clio@arvas.international"),
            subject=f"Re: {mail_item.subject}",
            body=next_reply,
            message_id=out_msg_id,
        )
        state.update_status(mail_item.message_id, state.STATUS_SENT)


def _handle_obit_import(mail_item, clf, config, dry_run: bool):
    """Hanterar returnerad [clio-obit] CSV — importerar bevakningslista och skickar kvitto."""
    import commands as cmd_module
    to_addr = _extract_email(mail_item.sender)
    result = cmd_module.dispatch("obit_import", mail_item, config)
    logger.info(f"[obit_import] {to_addr}: {result.reply_body[:80]}")
    if not dry_run:
        smtp_client.send_email(
            config=config,
            from_account_key=clf.account_key,
            to_addr=to_addr,
            subject=f"Re: {mail_item.subject}",
            body=result.reply_body + _quote_original(mail_item),
            reply_to_message_id=mail_item.message_id,
        )
        state.update_status(mail_item.message_id, state.STATUS_SENT)





def _send_intent_block_notification(mail_item, result, config) -> None:
    """
    Skickar blockeringsnotis till Fredrik när en SSF-fråga nekas av intent-gate.
    Liknande format som _send_flagged_notification men utan JA/NEJ-alternativ.
    """
    notify_addr = config.get("mail", "notify_address")
    sep = "━" * 40
    smtp_client.send_email(
        config=config,
        from_account_key="clio",
        to_addr=notify_addr,
        subject=f"[CLIO-BLOCKERING] {_short(mail_item.subject, 50)}",
        body=(
            f"Clio blockerade ett SSF-mail via behörighetskontroll.\n\n"
            f"{sep}\n"
            f"Från:  {mail_item.sender}\n"
            f"Ämne:  {mail_item.subject}\n"
            f"Orsak: {result.block_reason}\n"
            f"{sep}\n\n"
            f"Mail-text (utdrag):\n"
            f"{(mail_item.body or '')[:600]}"
            f"{'...' if len(mail_item.body or '') > 600 else ''}\n\n"
            f"{sep}\n"
            f"Ingen åtgärd krävs — mailet är sparat med status FLAGGAD.\n"
        ),
    )


def _run_ssf_intent_gate(
    mail_item,
    clf,
    config,
    dry_run: bool,
) -> bool:
    """
    Kör intent-klassificerarpipelinen för SSF-mail.

    Returnerar True om åtkomst är tillåten, False om blockerad.
    Vid blockering: skickar notis till Fredrik (om notify_admin) och
    uppdaterar mail-status till FLAGGAD.

    Avsiktligt fail-closed: vid oväntat fel blockeras mailet och loggas.
    """
    from intent_classifier import (
        build_pipeline,
        OllamaInjectionClient,
        ClaudeIntentClient,
    )

    sender_email = _extract_email(mail_item.sender)

    # Klientkonfiguration (faller tillbaka till defaults om sektionen saknas)
    def _cfg(section, key, fallback=""):
        try:
            return config.get(section, key, fallback=fallback)
        except Exception:
            return fallback

    ollama = OllamaInjectionClient(
        host=_cfg("intent", "ollama_host", "http://localhost:11434"),
        model=_cfg("intent", "ollama_model", "phi3:mini"),
        timeout=int(_cfg("intent", "ollama_timeout", "10")),
    )
    claude = ClaudeIntentClient(
        api_key=_cfg("claude", "api_key", ""),
        model=_cfg("intent", "claude_model", MODEL_HAIKU),
    )

    log_db = Path(__file__).parent / "events.db"

    # Odoo-synk: bygg sync-funktion om Odoo är konfigurerat
    odoo_sync_fn = None
    try:
        from odoo_sync import make_odoo_sync_fn
        odoo_sync_fn = make_odoo_sync_fn(config)
    except Exception as exc:
        logger.debug("[intent_gate] Odoo-synk ej tillgänglig: %s", exc)

    try:
        result = build_pipeline(
            sender=sender_email,
            subject=mail_item.subject or "",
            body=mail_item.body or "",
            matrix=_SSF_PERMISSION_MATRIX,
            ollama=ollama,
            claude=claude,
            log_db=log_db,
            odoo_available=odoo_sync_fn is not None,
            odoo_sync_fn=odoo_sync_fn,
        )
    except Exception as exc:
        # Oväntat fel i gate → fail-closed
        logger.error("[intent_gate] Oväntat fel: %s", exc, exc_info=True)
        if not dry_run:
            state.update_status(mail_item.message_id, state.STATUS_FLAGGED)
        return False

    if not result.allowed:
        logger.warning(
            "[intent_gate] Blockerad: %s — %s",
            sender_email,
            result.block_reason,
        )
        if result.notify_admin and not dry_run:
            try:
                _send_intent_block_notification(mail_item, result, config)
            except Exception as exc:
                logger.error("[intent_gate] Kunde inte skicka blockeringsnotis: %s", exc)
        if not dry_run:
            state.update_status(mail_item.message_id, state.STATUS_FLAGGED)
        return False

    if result.pii_warning:
        logger.info(
            "[intent_gate] PII-varning (tillåten): %s → %s",
            sender_email,
            mail_item.subject,
        )

    return True


def _handle_rag_query(mail_item, clf, thread_id: str, config, dry_run: bool):
    """ssf@/aiab@/gsf@ → multi-collection RAG + bilage-sparning i *minnet-mapp."""
    import subprocess
    import re
    import sys
    import json
    import uuid as _uuid
    from datetime import datetime as _dt
    import attachments as att_module

    to_addr    = _extract_email(mail_item.sender)
    account    = clf.account_key   # "ssf" | "aiab" | "gsf"

    # ── Intent-behörighetsgap (SSF-mail) ─────────────────────────────────────
    # Körs för ssf-konto: verifiera avsändare, injektionscheck, klassificera
    # intention och validera mot roll × PII-matris. Fail-closed vid fel.
    if account == "ssf":
        if not _run_ssf_intent_gate(mail_item, clf, config, dry_run):
            return

    # ── Läs config ───────────────────────────────────────────────────────────
    def _cfg(key, fallback=""):
        try:
            return config.get("rag_accounts", f"{account}_{key}", fallback=fallback)
        except Exception:
            return fallback

    collections_raw = _cfg("collections", "cap_ssf_crm" if account == "ssf" else f"mem_{account}")
    collections     = [c.strip() for c in collections_raw.split(",") if c.strip()]
    minnet_path_str = _cfg("minnet_path", "")
    minnet_path     = Path(minnet_path_str).expanduser() if minnet_path_str else None

    # ── Fråga ────────────────────────────────────────────────────────────────
    subject_clean = re.sub(
        r"^(Re|Fwd|Fw|Sv|VS):\s*", "", mail_item.subject or "", flags=re.IGNORECASE
    ).strip()
    body_raw   = mail_item.body or ""
    body_lines = [l for l in body_raw.splitlines() if l.strip() and not l.startswith(">")]
    first_para = " ".join(body_lines[:5]).strip()

    question = subject_clean
    if first_para and first_para.lower() != subject_clean.lower():
        question = f"{subject_clean}. {first_para}"
    if not question:
        question = "Ge en översikt av projektets innehåll"

    # ── Konversationshistorik ─────────────────────────────────────────────────
    history: list[dict] = []
    if thread_id:
        for msg in state.get_thread_history(thread_id):
            direction = msg.get("direction", "inbound")
            body      = (msg.get("body") or "").strip()
            clean_lines = []
            for line in body.splitlines():
                if line.startswith(">"):
                    break
                if line.startswith("---") and "mem_" in body:
                    break
                clean_lines.append(line)
            clean_body = "\n".join(clean_lines).strip()
            if clean_body:
                history.append({
                    "role":    "user" if direction == "inbound" else "assistant",
                    "content": clean_body,
                })

    # ── Bilagor: extrahera + spara till *minnet-mapp ─────────────────────────
    attachment_text: str | None = None
    att_names: list[str]        = []
    sender_slug = re.sub(r"[^a-z0-9]", "_", to_addr.split("@")[0].lower())[:20]
    datestamp   = _dt.utcnow().strftime("%Y%m%d_%H%M%S")

    for att in getattr(mail_item, "attachments", []):
        filepath = getattr(att, "filepath", None) or getattr(att, "path", None)
        filename = getattr(att, "filename", "") or ""
        if not filepath:
            continue
        ext = Path(filepath).suffix.lower()
        if ext not in {".pdf", ".docx", ".pptx", ".txt", ".csv", ".xlsx"}:
            continue
        try:
            result = att_module.extract(filepath)
            if result.text and result.text.strip():
                attachment_text = (attachment_text or "") + (
                    f"[{filename}]\n{result.text[:3000]}\n\n"
                )
                att_names.append(filename)
        except Exception as e:
            logger.warning(f"[rag_query] Kunde inte läsa bilaga {filename}: {e}")

        # Spara till *minnet-mapp
        if minnet_path and not dry_run:
            try:
                minnet_path.mkdir(parents=True, exist_ok=True)
                safe_name  = re.sub(r"[^\w\-.]", "_", filename)
                dest       = minnet_path / f"{datestamp}_{sender_slug}_{safe_name}"
                import shutil
                shutil.copy2(filepath, dest)
                logger.info(f"[rag_query] Bilaga sparad: {dest.name}")
            except Exception as e:
                logger.warning(f"[rag_query] Kunde inte spara bilaga till minnet: {e}")

    logger.info(
        f"[rag_query] {account}@ från {to_addr}: {question[:60]}"
        + (f" | collections: {collections}" )
        + (f" | historik: {len(history)} msg" if history else "")
        + (f" | bilagor: {att_names}" if att_names else "")
    )

    # ── Kör query.py mot alla collections, samla hits ─────────────────────────
    rag_script = Path(__file__).parent.parent / "clio-rag" / "query.py"
    combined_output_parts: list[str] = []

    for collection in collections:
        cmd = [
            sys.executable, str(rag_script),
            "--collection", collection,
            "--q",          question,
            "--top",        "4",
        ]
        if history:
            cmd += ["--history", json.dumps(history, ensure_ascii=False)]
        if attachment_text:
            cmd += ["--attachment-text", attachment_text]

        try:
            res = subprocess.run(
                cmd, capture_output=True, text=True, timeout=90,
                cwd=str(rag_script.parent),
            )
            out = res.stdout.strip() if res.returncode == 0 else f"[{collection}] Fel: {res.stderr[:150]}"
        except subprocess.TimeoutExpired:
            out = f"[{collection}] Tidsgräns överskreds."
        except Exception as e:
            out = f"[{collection}] Tekniskt fel: {e}"

        skip = ("Fråga:", "Collection:", "Söker", "Historik:", "Bilaga:")
        clean = "\n".join(
            l for l in out.splitlines() if not any(l.startswith(s) for s in skip)
        ).strip()
        if clean:
            combined_output_parts.append(clean)

    reply_text = "\n\n".join(combined_output_parts).strip() or "Inga träffar i projektminnet."

    # ── Bygg svarsmail ────────────────────────────────────────────────────────
    col_label    = " + ".join(collections)
    footer_parts = [f"📚 {col_label}"]
    if att_names:
        footer_parts.append(f"📎 Sparad i {account}minnet: {', '.join(att_names)}")

    reply_body = (
        f"**Fråga:** {subject_clean}\n\n"
        f"{reply_text}\n\n"
        f"---\n"
        + " | ".join(footer_parts)
    )

    if not dry_run:
        out_msg_id = f"<clio-rag-{_uuid.uuid4()}@arvas.international>"
        smtp_client.send_email(
            config=config,
            from_account_key=clf.account_key,
            to_addr=to_addr,
            subject=f"Re: {mail_item.subject}",
            body=reply_body + _quote_original(mail_item),
            reply_to_message_id=mail_item.message_id,
            message_id=out_msg_id,
        )
        state.save_mail(
            message_id=out_msg_id,
            account=config.get("mail", f"imap_user_{clf.account_key}",
                               fallback=f"{clf.account_key}@arvas.international"),
            sender=config.get("mail", f"imap_user_{clf.account_key}",
                              fallback=f"{clf.account_key}@arvas.international"),
            subject=f"Re: {mail_item.subject}",
            body=reply_body,
            date_received=_dt.utcnow().isoformat(),
            status=state.STATUS_SENT,
            action="RAG_QUERY",
            thread_id=thread_id,
            in_reply_to=mail_item.message_id,
            direction="outbound",
        )
        state.update_status(mail_item.message_id, state.STATUS_SENT)
        logger.info(f"[rag_query] Svar skickat till {to_addr}")


def _handle_self_query(mail_item, clf, config, dry_run: bool):
    """Admin frågar/ger kommando till Clio — svarar utan godkännandeflöde eller notiser."""
    import commands as cmd_module

    to_addr = _extract_email(mail_item.sender)
    command = cmd_module.resolve_command(mail_item.subject or "")

    if command:
        # Kommandobehandling — admins når hit, så alla kommandon är tillåtna
        result = cmd_module.dispatch(command, mail_item, config)
        logger.info(f"Command '{command}' dispatched for {to_addr}"
                    + (" [reasoning]" if result.is_reasoning else ""))
        if not dry_run:
            smtp_client.send_email(
                config=config,
                from_account_key=clf.account_key,
                to_addr=to_addr,
                subject=f"Re: {mail_item.subject}",
                body=result.reply_body + _quote_original(mail_item),
                reply_to_message_id=mail_item.message_id,
            )
            for out in result.outbound:
                smtp_client.send_email(
                    config=config,
                    from_account_key=out.from_account_key,
                    to_addr=out.to_addr,
                    subject=out.subject,
                    body=out.body,
                    message_id=out.message_id or None,
                )
            state.update_status(mail_item.message_id, state.STATUS_SENT)
    else:
        # Fri fråga — AI-svar med kunskapsbas
        knowledge = notion_client.get_knowledge_context(
            config, mail_subject=mail_item.subject, mail_body=mail_item.body,
            account_key=clf.account_key,
        )
        reply_text = reply_module.generate_self_query_reply(mail_item, config, knowledge=knowledge)
        logger.info(f"Self-query AI reply generated for {to_addr}")
        if not dry_run:
            smtp_client.send_email(
                config=config,
                from_account_key=clf.account_key,
                to_addr=to_addr,
                subject=f"Re: {mail_item.subject}",
                body=reply_text + _quote_original(mail_item),
                reply_to_message_id=mail_item.message_id,
            )
            state.update_status(mail_item.message_id, state.STATUS_SENT)


def _handle_help_for_anyone(mail_item, config, dry_run: bool):
    """Svarar på 'help'-kommando från valfri avsändare — ingen admin-behörighet krävs."""
    import commands as cmd_module
    to_addr = _extract_email(mail_item.sender)
    account_key = _account_key_for(mail_item.account, config)
    result = cmd_module.dispatch("help", mail_item, config)
    logger.info(f"Help dispatched to {to_addr}")
    if not dry_run:
        if not state.is_seen(mail_item.message_id):
            state.save_mail(
                message_id=mail_item.message_id,
                account=mail_item.account,
                sender=mail_item.sender,
                subject=mail_item.subject,
                body=mail_item.body,
                date_received=mail_item.date_received,
                status=state.STATUS_NEW,
                action="HELP",
            )
        smtp_client.send_email(
            config=config,
            from_account_key=account_key,
            to_addr=to_addr,
            subject=f"Re: {mail_item.subject}",
            body=result.reply_body,
            reply_to_message_id=mail_item.message_id,
        )
        state.update_status(mail_item.message_id, state.STATUS_SENT)


def _handle_faq(mail_item, clf, config, dry_run: bool):
    faq_page = config.get("mail", "faq_notion_page_id")
    faq_items = notion_client.get_faq(faq_page)
    match = faq_module.match_faq(mail_item, faq_items, config)
    fredrik_in_original = _fredrik_in_recipients(mail_item, config)

    if match.confidence == faq_module.CONFIDENCE_HIGH:
        reply_text = faq_module.generate_faq_reply(mail_item, match, config)
        logger.info(f"FAQ-svar genererat (match: {_short(match.question, 40)})")
        if not dry_run:
            smtp_client.send_email(
                config=config,
                from_account_key="info",
                to_addr=_extract_email(mail_item.sender),
                subject=f"Re: {mail_item.subject}",
                body=reply_text + _quote_original(mail_item),
                reply_to_message_id=mail_item.message_id,
            )
            if not fredrik_in_original:
                _send_copy(mail_item, reply_text, "FAQ-svar skickat autonomt", config)
            state.update_status(mail_item.message_id, state.STATUS_SENT)

    else:
        holding = faq_module.generate_holding_reply(mail_item, config)
        logger.info(f"Holding-svar genererat (konfidens: {match.confidence})")
        if not dry_run:
            smtp_client.send_email(
                config=config,
                from_account_key="info",
                to_addr=_extract_email(mail_item.sender),
                subject=f"Re: {mail_item.subject}",
                body=holding + _quote_original(mail_item),
                reply_to_message_id=mail_item.message_id,
            )
            if not fredrik_in_original:
                _send_info_to_fredrik(
                    mail_item, holding,
                    f"Låg FAQ-konfidens ({match.confidence}): {match.explanation}",
                    config,
                )
            state.update_status(mail_item.message_id, state.STATUS_SENT)


def _handle_auto_send(mail_item, clf, config, dry_run: bool):
    # Kontrollera om det är ett /update-kommando från en skrivbehörig coded-användare
    cmd = commands.resolve_command(mail_item.subject)
    if cmd == "update":
        result = commands.dispatch("update", mail_item, config)
        sender = _extract_email(mail_item.sender)
        if not dry_run:
            smtp_client.send_email(
                config=config,
                from_account_key="clio",
                to_addr=sender,
                subject=f"Re: {mail_item.subject}",
                body=result.reply_body + _quote_original(mail_item),
                reply_to_message_id=mail_item.message_id,
            )
            for outbound in result.outbound:
                smtp_client.send_email(
                    config=config,
                    from_account_key=outbound.from_account_key,
                    to_addr=outbound.to_addr,
                    subject=outbound.subject,
                    body=outbound.body,
                )
            state.update_status(mail_item.message_id, state.STATUS_SENT)
        return

    context = (
        "Detta är ett [CLIO-AUTO]-mail. "
        "Avsändaren är vitlistad och förväntar sig ett direkt svar utan mänsklig granskning."
    )
    knowledge = notion_client.get_knowledge_context(
        config, mail_subject=mail_item.subject, mail_body=mail_item.body,
        account_key=clf.account_key,
    )
    examples = state.get_learned_replies(limit=5)
    reply_text = reply_module.generate_reply(
        mail_item, context, config, knowledge=knowledge, examples=examples
    )
    fredrik_cc = _resolve_fredrik_cc(mail_item, config)
    logger.info(f"AUTO reply generated for {_short(mail_item.sender, 40)}"
                + (f" (CC: {fredrik_cc})" if fredrik_cc else ""))
    if not dry_run:
        smtp_client.send_email(
            config=config,
            from_account_key="clio",
            to_addr=_extract_email(mail_item.sender),
            subject=f"Re: {mail_item.subject}",
            body=reply_text + _quote_original(mail_item),
            reply_to_message_id=mail_item.message_id,
            cc_addrs=[fredrik_cc] if fredrik_cc else None,
        )
        # Skicka kopia till Fredrik bara om han inte redan är CC:ad
        if not fredrik_cc:
            _send_copy(mail_item, reply_text, "AUTO-svar skickat", config)
        state.update_status(mail_item.message_id, state.STATUS_SENT)


def _handle_approval(mail_item, clf, config, dry_run: bool):
    context = (
        "Skriv ett genomarbetat utkast. "
        "En människa (Fredrik) kommer att granska det innan det skickas."
    )
    knowledge = notion_client.get_knowledge_context(
        config, mail_subject=mail_item.subject, mail_body=mail_item.body,
        account_key=clf.account_key,
    )
    examples = state.get_learned_replies(limit=5)
    draft = reply_module.generate_reply(
        mail_item, context, config, knowledge=knowledge, examples=examples
    )
    appr_subject, appr_body = approval_module.build_approval_request(
        mail_item, draft, config
    )
    notify_addr = config.get("mail", "notify_address")
    approval_msg_id = f"<clio-approval-{uuid.uuid4()}@arvas.international>"

    fredrik_cc = _resolve_fredrik_cc(mail_item, config)
    logger.info(f"Draft + approval request prepared for {_short(mail_item.sender, 40)}"
                + (f" (CC on approval: {fredrik_cc})" if fredrik_cc else ""))
    if not dry_run:
        smtp_client.send_email(
            config=config,
            from_account_key="clio",
            to_addr=notify_addr,
            subject=appr_subject,
            body=appr_body,
            message_id=approval_msg_id,
        )
        mail_id = state.get_mail_id(mail_item.message_id)
        if mail_id:
            state.save_approval(
                mail_id=mail_id,
                draft=draft,
                approval_message_id=approval_msg_id,
                fredrik_cc=fredrik_cc,
            )
        state.update_status(mail_item.message_id, state.STATUS_PENDING)


def _handle_standard(mail_item, clf, config, dry_run: bool):
    sender_email = _extract_email(mail_item.sender)
    if state.is_blacklisted(sender_email):
        logger.info(f"Svartlistad avsändare {sender_email} — ingen åtgärd")
        state.update_status(mail_item.message_id, state.STATUS_FLAGGED)
        return

    # Registrera avsändaren i partners med detekterat språk (ej onboardad än)
    import commands as cmd_module
    lang = cmd_module._detect_language(sender_email, config)
    state.upsert_partner(sender_email, language=lang, role="contact")

    # Skicka hållsvar ("tack, vi återkommer") och lägg mailet i vänteläge
    holding = reply_module.generate_holding_reply_for_unknown(mail_item, config)
    account_key = clf.account_key
    logger.info(f"Hållsvar + flaggnotis för okänd avsändare {_short(mail_item.sender, 40)}")
    if not dry_run:
        smtp_client.send_email(
            config=config,
            from_account_key=account_key,
            to_addr=sender_email,
            subject=f"Re: {mail_item.subject}",
            body=holding + _quote_original(mail_item),
            reply_to_message_id=mail_item.message_id,
        )
        notif_msg_id = _send_flagged_notification(mail_item, config)
        mail_id = state.get_mail_id(mail_item.message_id)
        if mail_id and notif_msg_id:
            state.save_flagged_notification(mail_id, notif_msg_id, sender_email)
        state.update_status(mail_item.message_id, state.STATUS_WAITING)


# ── Notifieringshjälpare ──────────────────────────────────────────────────────

def _send_copy(mail_item, reply_text: str, label: str, config):
    """Kopia av skickat svar till Fredrik (ingen JA/NEJ krävs)."""
    notify_addr = config.get("mail", "notify_address")
    smtp_client.send_email(
        config=config,
        from_account_key="clio",
        to_addr=notify_addr,
        subject=f"[CLIO-KOPIA] {label}: {_short(mail_item.subject, 50)}",
        body=(
            f"Clio skickade följande svar automatiskt.\n\n"
            f"Till: {mail_item.sender}\n"
            f"Originalämne: {mail_item.subject}\n\n"
            f"{reply_text}"
        ),
    )


def _send_info_to_fredrik(mail_item, draft: str, label: str, config):
    """Informationsmail till Fredrik om holding-svar (ingen JA/NEJ)."""
    notify_addr = config.get("mail", "notify_address")
    smtp_client.send_email(
        config=config,
        from_account_key="info",
        to_addr=notify_addr,
        subject=f"[CLIO-INFO] {_short(label, 50)}: {_short(mail_item.subject, 40)}",
        body=(
            f"Clio skickade ett holding-svar. Detaljer nedan.\n\n"
            f"Från: {mail_item.sender}\n"
            f"Ämne: {mail_item.subject}\n"
            f"Anledning: {label}\n\n"
            f"Skickat svar:\n{draft}"
        ),
    )


def _send_flagged_notification(mail_item, config) -> str:
    """
    Notifiering till Fredrik om flaggat mail (ej vitlistad avsändare).
    Returnerar det genererade Message-ID:t för uppföljning.
    """
    notify_addr = config.get("mail", "notify_address")
    wl_kw  = config.get("mail", "whitelist_keyword",  fallback="VITLISTA")
    bl_kw  = config.get("mail", "blacklist_keyword",  fallback="SVARTLISTA")
    kp_kw  = config.get("mail", "keep_keyword",       fallback="BEHÅLL")
    notif_msg_id = f"<flagged-{uuid.uuid4()}@clio.arvas.international>"
    sender_email = _extract_email(mail_item.sender)
    sep = "━" * 40
    smtp_client.send_email(
        config=config,
        from_account_key="clio",
        to_addr=notify_addr,
        subject=f"[CLIO-FLAGGAD] Okänd avsändare: {_short(mail_item.sender, 50)}",
        message_id=notif_msg_id,
        body=(
            f"Clio fick ett mail från en ej vitlistad avsändare och skickade standardsvar.\n\n"
            f"{sep}\n"
            f"Från:  {mail_item.sender}\n"
            f"Ämne:  {mail_item.subject}\n"
            f"{sep}\n\n"
            f"{mail_item.body[:1000]}"
            f"{'...' if len(mail_item.body) > 1000 else ''}\n\n"
            f"{sep}\n"
            f"Svara på detta mail med ett av följande:\n\n"
            f"  {wl_kw}    — lägg till {sender_email} i vitlistan\n"
            f"  {bl_kw} — blockera {sender_email} permanent\n"
            f"  {kp_kw}      — behåll som olistad (ingen åtgärd)\n"
            f"{sep}\n"
        ),
    )
    return notif_msg_id


# ── Vitlista/svartlista-svar från Fredrik ─────────────────────────────────────

def check_flagged_responses(config):
    """
    Kontrollerar om Fredrik svarat VITLISTA/SVARTLISTA/BEHÅLL på flaggade notifieringar.
    Anropas i slutet av varje poll-cykel.
    """
    wl_kw = config.get("mail", "whitelist_keyword",  fallback="VITLISTA").upper()
    bl_kw = config.get("mail", "blacklist_keyword",  fallback="SVARTLISTA").upper()
    kp_kw = config.get("mail", "keep_keyword",       fallback="BEHÅLL").upper()
    notify_addr = config.get("mail", "notify_address").lower()
    wl_page_id  = config.get("mail", "whitelist_notion_page_id", fallback="")

    pending = state.get_pending_flagged_notifications()
    if not pending:
        return

    host     = config.get("mail", "imap_host")
    port     = int(config.get("mail", "imap_port"))
    imap_user = config.get("mail", "imap_user_clio")
    imap_pw   = config.get("mail", "imap_password_clio")

    try:
        import imaplib, email as email_lib
        from email.header import decode_header as _dh

        timeout = int(config.get("mail", "imap_timeout_seconds", fallback="30"))
        conn = imaplib.IMAP4_SSL(host, port, timeout=timeout)
        conn.login(imap_user, imap_pw)
        conn.select("INBOX")

        for row in pending:
            notif_id   = row["id"]
            notif_msgid = row["notification_message_id"]
            sender_email = row["sender_email"]

            _, data = conn.uid("search", None, f'HEADER In-Reply-To "{notif_msgid}"')
            uids = data[0].split() if data[0] else []

            for uid in uids:
                _, msg_data = conn.uid("fetch", uid, "(RFC822)")
                raw = msg_data[0][1]
                msg = email_lib.message_from_bytes(raw)

                from_raw = "".join(
                    p.decode(e or "utf-8") if isinstance(p, bytes) else p
                    for p, e in _dh(msg.get("From", ""))
                ).lower()
                if notify_addr not in from_raw:
                    continue

                body = _get_plain_body(msg).strip().upper()
                response = None
                for line in body.splitlines():
                    line = line.strip()
                    if line == wl_kw:
                        response = wl_kw
                        break
                    if line == bl_kw:
                        response = bl_kw
                        break
                    if line == kp_kw:
                        response = kp_kw
                        break

                if response is None:
                    continue

                state.record_flagged_response(notif_id, response)

                if response == wl_kw and wl_page_id:
                    notion_client.add_to_whitelist(wl_page_id, sender_email)
                    logger.info(f"Vitlistad på Fredriks begäran: {sender_email}")
                    import commands as cmd_module
                    lang = cmd_module._detect_language(sender_email, config)
                    state.upsert_partner(sender_email, language=lang, role="contact")
                    _process_waiting_mails(sender_email, config)
                elif response == bl_kw:
                    state.add_to_blacklist(sender_email)
                    state.upsert_partner(sender_email, role="blacklisted")
                    logger.info(f"Svartlistad på Fredriks begäran: {sender_email}")
                elif response == kp_kw:
                    logger.info(f"Behålls olistad: {sender_email} — skickar standardsvar")
                    _send_standard_for_waiting(sender_email, config)
                break

        conn.logout()

    except Exception as e:
        logger.error(f"Error checking flagged responses: {e}")


# ── Väntande mail ────────────────────────────────────────────────────────────

def _reconstruct_mail_item(mail_data: dict, config):
    """Bygger ett minimalt MailItem från en state.db-rad (utan to/cc-headers)."""
    from imap_client import MailItem, AttachmentMeta, SUPPORTED_EXTENSIONS

    # Försök hitta sparade bilagor på disk
    _raw_attachments = config.get("mail", "attachments_dir", fallback="attachments")
    attachments_dir = Path(_raw_attachments)
    if not attachments_dir.is_absolute():
        attachments_dir = Path(__file__).parent / _raw_attachments
    attachments = []
    # short_id = sista 12 tecken av rensat message_id (nytt format från imap_client)
    short_id = re.sub(r"[^a-zA-Z0-9]", "", mail_data["message_id"])[-12:]
    # Fallback: matcha på datum + avsändar-lokal (gamla mappar saknar short_id)
    sender_raw = _extract_email(mail_data.get("sender", ""))
    sender_local = re.sub(r"[^a-zA-Z0-9åäöÅÄÖ.\-]", "", sender_raw.split("@")[0])[:20]
    date_prefix = mail_data.get("date_received", "")[:10]
    folder_prefix = f"{date_prefix}_{sender_local}" if date_prefix and sender_local else ""

    if attachments_dir.exists():
        for folder in attachments_dir.iterdir():
            if not folder.is_dir():
                continue
            # Primär match: short_id i mappnamnet (nytt format)
            # Fallback: datum+avsändare (gamla mappar)
            if short_id in folder.name or (folder_prefix and folder.name.startswith(folder_prefix)):
                for f in folder.iterdir():
                    if f.suffix.lower() in SUPPORTED_EXTENSIONS:
                        attachments.append(AttachmentMeta(
                            filename=f.name,
                            filepath=str(f),
                            content_type="application/octet-stream",
                        ))
                break

    return MailItem(
        message_id=mail_data["message_id"],
        account=mail_data["account"],
        sender=mail_data["sender"],
        subject=mail_data["subject"] or "",
        body=mail_data["body"] or "",
        date_received=mail_data["date_received"] or "",
        raw_uid="",
        to_addresses=[],
        cc_addresses=[],
        attachments=attachments,
    )


def _process_waiting_mails(sender_email: str, config):
    """
    Hämtar alla väntande mail från avsändaren och skickar riktiga AI-svar.
    Anropas när Fredrik svarat VITLISTA.
    """
    waiting = state.get_waiting_mails_for_sender(sender_email)
    if not waiting:
        logger.info(f"Inga väntande mail från {sender_email}")
        return

    logger.info(f"{len(waiting)} väntande mail från {sender_email} — bearbetar nu")
    for mail_data in waiting:
        try:
            mail_item = _reconstruct_mail_item(mail_data, config)
            knowledge = notion_client.get_knowledge_context(
                config, mail_subject=mail_item.subject, mail_body=mail_item.body,
                account_key=_account_key_for(mail_item.account, config),
            )
            examples = state.get_learned_replies(limit=5)
            reply_text = reply_module.generate_reply(
                mail_item,
                "Avsändaren är nu vitlistad och väntar på svar.",
                config,
                knowledge=knowledge,
                examples=examples,
            )
            fredrik_cc = _resolve_fredrik_cc(mail_item, config)
            smtp_client.send_email(
                config=config,
                from_account_key=_account_key_for(mail_item.account, config),
                to_addr=_extract_email(mail_item.sender),
                subject=f"Re: {mail_item.subject}",
                body=reply_text + _quote_original(mail_item),
                reply_to_message_id=mail_item.message_id,
                cc_addrs=[fredrik_cc] if fredrik_cc else None,
            )
            state.update_status(mail_item.message_id, state.STATUS_SENT)
            logger.info(f"Väntande mail besvarat: {_short(mail_item.subject, 50)}")
        except Exception as e:
            logger.error(f"Fel vid bearbetning av väntande mail {mail_data['message_id']}: {e}")


def _send_standard_for_waiting(sender_email: str, config):
    """
    Skickar standardsvar på väntande mail när Fredrik svarat BEHÅLL.
    """
    waiting = state.get_waiting_mails_for_sender(sender_email)
    for mail_data in waiting:
        try:
            mail_item = _reconstruct_mail_item(mail_data, config)
            std_reply = reply_module.generate_standard_reply(mail_item, config)
            smtp_client.send_email(
                config=config,
                from_account_key=_account_key_for(mail_item.account, config),
                to_addr=_extract_email(mail_item.sender),
                subject=f"Re: {mail_item.subject}",
                body=std_reply + _quote_original(mail_item),
                reply_to_message_id=mail_item.message_id,
            )
            state.update_status(mail_item.message_id, state.STATUS_FLAGGED)
            logger.info(f"Standardsvar skickat för BEHÅLL: {_short(mail_item.subject, 50)}")
        except Exception as e:
            logger.error(f"Fel vid standardsvar för väntande mail {mail_data['message_id']}: {e}")


def _auto_process_newly_whitelisted(config, dry_run: bool = False):
    """
    Kontrollerar om några WAITING-mail har avsändare som nu är vitlistade.
    Skickar svar på dem automatiskt — oavsett om vitlistningen gjordes via
    mail-svar eller direkt i TUI:n.
    """
    import sqlite3 as _sql
    try:
        whitelist_page = config.get("mail", "whitelist_notion_page_id")
        whitelist = notion_client.get_whitelist(whitelist_page)
        if not whitelist:
            return

        with _sql.connect(str(state.DB_PATH)) as con:
            con.row_factory = _sql.Row
            rows = con.execute(
                "SELECT DISTINCT sender FROM mail WHERE status = ?",
                (state.STATUS_WAITING,)
            ).fetchall()

        for row in rows:
            sender_email = _extract_email(row["sender"]).lower()
            if sender_email in whitelist:
                logger.info(f"Vitlistad avsändare med väntande mail: {sender_email}")
                if not dry_run:
                    _process_waiting_mails(sender_email, config)
    except Exception as e:
        logger.error(f"Fel vid kontroll av nyligen vitlistade: {e}")
