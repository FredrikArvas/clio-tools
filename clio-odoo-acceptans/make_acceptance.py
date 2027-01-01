"""
make_acceptance.py
Gör en acceptanstestkopia (<db>_acc) av en Odoo 19-databas. Körs på servern.

Usage:
    python3 make_acceptance.py --db DB [--run] [--replace] [--suffix _t1] [--url URL]

Default: torrkörning (bara läsningar). --run skapar kopian, --replace tillåter
att en befintlig <db>_acc raderas först.

Kopian ägs av en särskild Postgres-roll tills allt är verifierat. Odoo listar
bara databaser som ägs av dess egen användare, så varken cron eller webben ser
en halvfärdig kopia. Vid fel blir kopian kvar i det dolda läget.
"""

import argparse
import configparser
import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

from sanitize import RESULT_PREFIX, TARGET_PATTERN, TARGET_SUFFIX, is_kept

ODOO_CONTAINER = "odoo19-odoo-1"
DB_CONTAINER = "odoo19-db-1"
ODOO_CONFIG = "/etc/odoo/odoo.conf"
FILESTORE_ROOT = "/var/lib/odoo/.local/share/Odoo/filestore"
HOLD_ROLE = "clio_acc_hold"
SANITIZE_FILE = Path(__file__).parent / "sanitize.py"
ENV_FILE = Path(__file__).parent.parent / ".env"
KEEP_VARIABLE = "ACCEPTANCE_KEEP_LOGINS"
DB_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,58}$")
SHORT_TIMEOUT = 120
LONG_TIMEOUT = 3600

logger = logging.getLogger("clio-odoo-acceptans")


class AcceptanceError(Exception):
    """Ett steg misslyckades. Meddelandet får innehålla hemligheter aldrig."""


def _run(command: list, input_text: str = None, timeout: int = SHORT_TIMEOUT) -> str:
    try:
        result = subprocess.run(
            command, input=input_text, capture_output=True,
            text=True, encoding="utf-8", timeout=timeout,
        )
    except subprocess.TimeoutExpired as error:
        raise AcceptanceError(f"timeout efter {timeout}s: {' '.join(command[:5])}") from error
    if result.returncode != 0:
        lines = result.stderr.strip().splitlines()
        detail = lines[-1][:300] if lines else f"rc={result.returncode}"
        raise AcceptanceError(f"{' '.join(command[:5])}: {detail}")
    return result.stdout


def _psql(user: str, sql: str, database: str = "postgres") -> list:
    output = _run([
        "docker", "exec", "-i", DB_CONTAINER,
        "psql", "-X", "-q", "-At", "-v", "ON_ERROR_STOP=1", "-U", user, "-d", database,
    ], input_text=sql)
    return [line for line in output.splitlines() if line]


def load_keep_logins() -> tuple:
    """Personkonton utöver admin, ur miljön eller clio-tools/.env."""
    raw = os.environ.get(KEEP_VARIABLE, "")
    if not raw and ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
            key, _, value = line.partition("=")
            if key.strip() == KEEP_VARIABLE:
                raw = value.strip()
    logins = tuple(name.strip() for name in raw.split(",") if name.strip())
    if not logins:
        raise AcceptanceError(f"{KEEP_VARIABLE} saknas i miljön och i {ENV_FILE}")
    return logins


def target_name(source: str, suffix: str = TARGET_SUFFIX) -> str:
    """Validerar källan och returnerar målnamnet."""
    if not DB_NAME_PATTERN.match(source):
        raise AcceptanceError(f"ogiltigt databasnamn: {source!r}")
    if re.search(TARGET_PATTERN, source):
        raise AcceptanceError(f"källan {source!r} är redan en testkopia")
    if not re.fullmatch(TARGET_PATTERN, suffix):
        raise AcceptanceError(f"ogiltigt suffix: {suffix!r}")
    return source + suffix


def _database_info(user: str, name: str) -> tuple:
    """(ägare, collate, ctype) eller None. name är validerat av target_name."""
    rows = _psql(user, (
        "SELECT pg_get_userbyid(datdba), datcollate, datctype "
        f"FROM pg_database WHERE datname = '{name}';"
    ))
    return tuple(rows[0].split("|")) if rows else None


def _configured_databases() -> list:
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(_run(["docker", "exec", ODOO_CONTAINER, "cat", ODOO_CONFIG]))
    raw = parser.get("options", "db_name", fallback="")
    return [] if raw in ("", "False") else [name.strip() for name in raw.split(",")]


def preflight(source: str, suffix: str = TARGET_SUFFIX) -> dict:
    """Läsande kontroller. Returnerar det som resten av körningen behöver."""
    target = target_name(source, suffix)
    user = _run(["docker", "exec", DB_CONTAINER, "printenv", "POSTGRES_USER"]).strip()
    info = _database_info(user, source)
    if not info:
        raise AcceptanceError(f"källdatabasen {source!r} finns inte")
    if info[0] != user:
        raise AcceptanceError(
            f"{source!r} ägs av {info[0]!r}, inte {user!r}. Döljningen går inte att lita på."
        )
    if target in _configured_databases():
        raise AcceptanceError(f"{target!r} står i db_name i {ODOO_CONFIG}, cron skulle se den")
    _run(["docker", "exec", ODOO_CONTAINER, "test", "-d", f"{FILESTORE_ROOT}/{source}"])
    return {
        "source": source, "target": target, "user": user,
        "collate": info[1], "ctype": info[2],
        "target_exists": _database_info(user, target) is not None,
    }


def describe_users(plan: dict, keep_logins: tuple) -> tuple:
    """(undantagna logins, antal som skulle bytas) i källan."""
    logins = _psql(plan["user"], "SELECT login FROM res_users ORDER BY login;", plan["source"])
    kept = [login for login in logins if is_kept(login, keep_logins)]
    return kept, len(logins) - len(kept)


def unmatched_logins(keep_logins: tuple, kept: list) -> list:
    """Konfigurerade konton som inte finns i databasen (felstavning eller platshållare)."""
    found = {login.lower() for login in kept}
    return [name for name in keep_logins if name.lower() not in found]


def create_hidden_database(plan: dict) -> None:
    user, target = plan["user"], plan["target"]
    if plan["target_exists"]:
        _psql(user, f'DROP DATABASE "{target}" WITH (FORCE);')
    _psql(user, (
        "DO $$ BEGIN IF NOT EXISTS "
        f"(SELECT 1 FROM pg_roles WHERE rolname = '{HOLD_ROLE}') "
        f"THEN CREATE ROLE {HOLD_ROLE} NOLOGIN; END IF; END $$;"
    ))
    _psql(user, (
        f'CREATE DATABASE "{target}" OWNER {HOLD_ROLE} TEMPLATE template0 '
        f"ENCODING 'UTF8' LC_COLLATE '{plan['collate']}' LC_CTYPE '{plan['ctype']}';"
    ))


def copy_database(plan: dict) -> None:
    """pg_dump | pg_restore i db-containern. Prod behöver inte stoppas."""
    base = ["docker", "exec"]
    dump = subprocess.Popen(
        base + [DB_CONTAINER, "pg_dump", "-U", plan["user"], "-Fc", plan["source"]],
        stdout=subprocess.PIPE,
    )
    restore = subprocess.Popen(
        base + ["-i", DB_CONTAINER, "pg_restore", "-U", plan["user"],
                "--no-owner", "--exit-on-error", "-d", plan["target"]],
        stdin=dump.stdout,
    )
    dump.stdout.close()
    try:
        restore_code = restore.wait(timeout=LONG_TIMEOUT)
        dump_code = dump.wait(timeout=SHORT_TIMEOUT)
    except subprocess.TimeoutExpired as error:
        dump.kill()
        restore.kill()
        raise AcceptanceError("timeout vid databaskopiering") from error
    if dump_code or restore_code:
        raise AcceptanceError(f"kopieringen misslyckades (dump={dump_code}, restore={restore_code})")


def copy_filestore(plan: dict) -> None:
    source = f"{FILESTORE_ROOT}/{plan['source']}"
    target = f"{FILESTORE_ROOT}/{plan['target']}"
    _run(["docker", "exec", ODOO_CONTAINER, "rm", "-rf", "--", target])
    _run(["docker", "exec", ODOO_CONTAINER, "cp", "-a", "--", source, target],
         timeout=LONG_TIMEOUT)


def neutralize(plan: dict) -> None:
    _run([
        "docker", "exec", ODOO_CONTAINER, "odoo", "neutralize",
        "--config", ODOO_CONFIG, "-d", plan["target"],
    ], timeout=LONG_TIMEOUT)


def sanitize_in_odoo(plan: dict, keep_logins: tuple, base_url: str) -> dict:
    """Kör sanitize.py i odoo shell. Vid fel följer hela utskriften med."""
    code = SANITIZE_FILE.read_text(encoding="utf-8")
    code += f"\nrun_in_shell(env, {keep_logins!r}, {base_url!r})\n"
    command = ["docker", "exec", "-i", ODOO_CONTAINER, "odoo", "shell",
               "--config", ODOO_CONFIG, "-d", plan["target"], "--no-http"]
    try:
        shell = subprocess.run(command, input=code, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=LONG_TIMEOUT)
    except subprocess.TimeoutExpired as error:
        raise AcceptanceError(f"timeout efter {LONG_TIMEOUT}s: odoo shell") from error
    found = [line for line in shell.stdout.splitlines() if line.startswith(RESULT_PREFIX)]
    if shell.returncode != 0 or not found:
        output = "\n".join(part.strip() for part in (shell.stderr, shell.stdout) if part.strip())
        raise AcceptanceError(f"odoo shell gav inget resultat (slutkod {shell.returncode}):\n{output}")
    result = json.loads(found[0][len(RESULT_PREFIX):])
    if result.get("traceback"):
        logger.error("%s", result["traceback"])
    return result


def publish(plan: dict) -> None:
    """Sista steget: gör kopian synlig för Odoo."""
    _psql(plan["user"], f'ALTER DATABASE "{plan["target"]}" OWNER TO "{plan["user"]}";')


def build(plan: dict, keep_logins: tuple, base_url: str) -> dict:
    steps = (
        ("skapar dold databas", create_hidden_database),
        ("kopierar databasen", copy_database),
        ("kopierar filestore", copy_filestore),
        ("neutraliserar", neutralize),
    )
    for label, step in steps:
        logger.info("%s", label)
        step(plan)
    logger.info("byter lösenord och verifierar")
    result = sanitize_in_odoo(plan, keep_logins, base_url)
    if result.get("problems"):
        raise AcceptanceError("; ".join(result["problems"]))
    logger.info("publicerar %s", plan["target"])
    publish(plan)
    return result


def _parse_arguments(argv: list) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Acceptanstestkopia av en Odoo 19-databas")
    parser.add_argument("--db", required=True, help="Källdatabas (prod)")
    parser.add_argument("--run", action="store_true", help="Kör skarpt (default: torrkörning)")
    parser.add_argument("--replace", action="store_true", help="Radera befintlig <db>_acc")
    parser.add_argument("--suffix", default=TARGET_SUFFIX, help="_acc (standard) eller _t1, _t2 ...")
    parser.add_argument("--url", default="", help="web.base.url för kopian")
    return parser.parse_args(argv)


def _report(plan: dict, result: dict, has_url: bool) -> None:
    print(f"\nKlar: {plan['target']}")
    print(f"Behöll lösenordet: {', '.join(result['kept'])}")
    print(f"Slumpade lösenord: {result['scrambled']} konton")
    if result["parameters"]:
        print("Granska dessa systemparametrar (externa integrationer kan vara kvar):")
        for name in result["parameters"]:
            print(f"  - {name}")
    if not has_url:
        print("OBS: web.base.url pekar fortfarande på prod (ange --url).")


def main(argv: list = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = _parse_arguments(argv)
    try:
        keep_logins = load_keep_logins()
        plan = preflight(args.db, args.suffix)
        kept, scrambled = describe_users(plan, keep_logins)
        print(f"{plan['source']} -> {plan['target']}")
        print(f"Behåller lösenordet: {', '.join(kept) or '(inga)'}")
        print(f"Får slumpat lösenord: {scrambled} konton")
        for name in unmatched_logins(keep_logins, kept):
            print(f"VARNING: {name!r} i {KEEP_VARIABLE} finns inte i {plan['source']}")
        if plan["target_exists"]:
            print(f"{plan['target']} finns redan och raderas bara med --replace.")
        if not args.run:
            print("TORRKÖRNING — inget ändrat. Lägg till --run.")
            return 0
        if plan["target_exists"] and not args.replace:
            raise AcceptanceError(f"{plan['target']} finns redan, lägg till --replace")
        result = build(plan, keep_logins, args.url)
    except AcceptanceError as error:
        logger.error("%s", error)
        logger.error("Har en kopia påbörjats ligger den kvar dold. Kör då om med --run --replace.")
        return 1
    _report(plan, result, bool(args.url))
    return 0


if __name__ == "__main__":
    sys.exit(main())
