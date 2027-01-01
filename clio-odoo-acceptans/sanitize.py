"""
sanitize.py
Städar en neutraliserad kopia inifrån Odoo. make_acceptance.py skickar hela
filen på stdin till `odoo shell`, därför bara standardbiblioteket här.

Körs ENDAST mot en databas vars namn slutar på _acc.
"""

import json
import re
import secrets
import traceback
import uuid

RESULT_PREFIX = "##CLIO##"
TARGET_SUFFIX = "_acc"
# Tillåtna kopienamn: <db>_acc eller testdatabas <db>_t1, _t2 ...
TARGET_PATTERN = r"_(acc|t[0-9]+)$"
ALWAYS_KEPT = "admin"
KEEP_PREFIX = "svc"
# Botkontot som synkjobben loggar in med. Bara namnet före @, repot är publikt.
KEEP_BOT = "clio-bot"
DUMMY_MAIL_SERVER = "neutralization - disable emails"


def is_kept(login: str, keep_logins: tuple) -> bool:
    """Sant för konton som behåller lösenord och övriga inloggningsvägar."""
    lowered = (login or "").strip().lower()
    named = {name.lower() for name in (ALWAYS_KEPT, *keep_logins)}
    return (lowered in named or lowered.startswith(KEEP_PREFIX)
            or lowered.split("@")[0] == KEEP_BOT)


def _rows(cr, query: str, params: tuple = ()) -> list:
    cr.execute(query, params)
    return cr.fetchall()


def _has_column(cr, table: str, column: str) -> bool:
    return bool(_rows(
        cr,
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = %s AND column_name = %s",
        (table, column),
    ))


def _scramble_passwords(env, user_ids: list) -> None:
    """Sätter ett unikt slumpat lösenord som varken sparas eller loggas.

    Går förbi write() med flit: annars köar mail-modulen ett
    säkerhetsmeddelande till varje användare.
    """
    users = env["res.users"]
    context = users._crypt_context()
    for user_id in user_ids:
        users._set_encrypted_password(user_id, context.hash(secrets.token_urlsafe(32)))


def _remove_other_logins(cr, user_ids: list) -> None:
    """Tar bort API-nycklar, passkeys, OAuth-kopplingar och signup-status."""
    ids = tuple(user_ids)
    if ids and _has_column(cr, "res_users_apikeys", "user_id"):
        cr.execute("DELETE FROM res_users_apikeys WHERE user_id IN %s", (ids,))
    if ids and _has_column(cr, "auth_passkey_key", "create_uid"):
        cr.execute("DELETE FROM auth_passkey_key WHERE create_uid IN %s", (ids,))
    if ids and _has_column(cr, "res_users", "oauth_uid"):
        cr.execute(
            "UPDATE res_users SET oauth_uid = NULL, oauth_access_token = NULL, "
            "oauth_provider_id = NULL WHERE id IN %s",
            (ids,),
        )
    if _has_column(cr, "res_partner", "signup_type"):
        cr.execute("UPDATE res_partner SET signup_type = NULL WHERE signup_type IS NOT NULL")


def _set_identity(env, base_url: str) -> None:
    """Ny hemlighet ogiltigförklarar sessioner, återställnings- och magic-länkar."""
    params = env["ir.config_parameter"].sudo()
    params.set_param("database.secret", str(uuid.uuid4()))
    params.set_param("database.uuid", str(uuid.uuid1()))
    if base_url:
        params.set_param("web.base.url", base_url)
        params.set_param("web.base.url.freeze", "True")


def _cancel_queued_mail(cr) -> None:
    if _has_column(cr, "mail_mail", "state"):
        cr.execute("UPDATE mail_mail SET state = 'cancel' WHERE state IN ('outgoing', 'exception')")


def find_problems(cr) -> list:
    """Kontrollerar att kopian inte kan skicka eller hämta något på egen hand."""
    problems = []
    servers = _rows(
        cr, "SELECT count(*) FROM ir_mail_server WHERE active AND name != %s",
        (DUMMY_MAIL_SERVER,),
    )[0][0]
    if servers:
        problems.append(f"{servers} utgående mailservrar är aktiva")
    if _has_column(cr, "fetchmail_server", "active"):
        fetchers = _rows(cr, "SELECT count(*) FROM fetchmail_server WHERE active")[0][0]
        if fetchers:
            problems.append(f"{fetchers} inkommande mailservrar är aktiva")
    crons = _rows(
        cr,
        "SELECT count(*) FROM ir_cron c WHERE c.active AND c.id NOT IN ("
        "SELECT res_id FROM ir_model_data WHERE model = 'ir.cron' "
        "AND module = 'base' AND name = 'autovacuum_job')",
    )[0][0]
    if crons:
        problems.append(f"{crons} cron-jobb är aktiva")
    flag = _rows(cr, "SELECT value FROM ir_config_parameter WHERE key = 'database.is_neutralized'")
    if not flag or flag[0][0].lower() != "true":
        problems.append("databasen är inte markerad som neutraliserad")
    return problems


def _secret_parameter_names(cr) -> list:
    """Parameternamn (aldrig värden) som kan peka på externa integrationer."""
    return [row[0] for row in _rows(
        cr,
        "SELECT key FROM ir_config_parameter "
        "WHERE key ~* '(key|token|secret|password|webhook)' "
        "AND key NOT LIKE 'database.%%' ORDER BY key",
    )]


def sanitize(env, keep_logins: tuple, base_url: str = "") -> dict:
    """Byter lösenord, stänger övriga vägar in och verifierar. Committar vid OK."""
    cr = env.cr
    if not re.search(TARGET_PATTERN, cr.dbname):
        raise RuntimeError(f"vägrar: {cr.dbname!r} matchar inte {TARGET_PATTERN}")

    users = _rows(cr, "SELECT id, login, active FROM res_users ORDER BY login")
    kept = [(login, active) for _, login, active in users if is_kept(login, keep_logins)]
    others = [user_id for user_id, login, _ in users if not is_kept(login, keep_logins)]
    if not any(active and not login.lower().startswith(KEEP_PREFIX) for login, active in kept):
        raise RuntimeError("inget aktivt personkonto behåller sitt lösenord")

    _scramble_passwords(env, others)
    _remove_other_logins(cr, others)
    _cancel_queued_mail(cr)
    _set_identity(env, base_url)
    env.flush_all()

    problems = find_problems(cr)
    if problems:
        cr.rollback()
    else:
        cr.commit()
    return {
        "problems": problems,
        "kept": [login for login, _ in kept],
        "scrambled": len(others),
        "parameters": _secret_parameter_names(cr),
    }


def run_in_shell(env, keep_logins: tuple, base_url: str) -> None:
    """Ingång från odoo shell: skriver resultatet som en JSON-rad."""
    try:
        result = sanitize(env, keep_logins, base_url)
    except Exception as error:
        env.cr.rollback()
        result = {"problems": [f"{type(error).__name__}: {str(error)[:200]}"],
                  "traceback": traceback.format_exc()}
    print(RESULT_PREFIX + json.dumps(result))
