"""
load_test_data.py
Fyller testmiljön med data ur nattens säkerhetskopia. Körs på servern.

Usage:
    python3 load_test_data.py --db DB [--db DB2 ...] [--run] [--replace]

Default: torrkörning (bara läsningar). --replace tillåter att en databas som redan
finns i test raderas först. Produktionen läses inte, bara säkerhetskopian.

Är säkerhetskopian äldre än koden i test uppgraderas den dolda kopian före städningen.

Databasen återställs under ett tillfälligt namn som ägs av en särskild Postgres-roll,
så Odoo ser den inte. Den får sitt riktiga namn först när den är neutraliserad,
rensad på hemligheter och har nya lösenord. Vid fel blir den kvar dold.
"""

import argparse
import gzip
import json
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "clio-odoo-acceptans"))

import check_isolation as isolation  # noqa: E402
import make_acceptance as acceptance  # noqa: E402
import release  # noqa: E402

BACKUP_ROOT = Path(os.environ.get("ODOO_BACKUP_ROOT", "/mnt/wde2/Dropbox/backup/elitedeskgpu"))
SECRETS_FILE = Path(os.environ.get("ODOO_TEST_ROOT", str(Path.home() / "odoo19-test"))) / "stack" / "secrets.json"
TEST_ODOO = f"{isolation.PROJECT}-odoo-1"
TEST_DB = f"{isolation.PROJECT}-db-1"
TEST_PROXY = f"{isolation.PROJECT}-proxy-1"
# Tillfälligt namn. Måste matcha sanitize.TARGET_PATTERN, annars vägrar städningen.
HIDDEN_SUFFIX = "_t0"
NEO4J_PARAMETER = "examensbyran_family_tree.neo4j_password"

# Hemligheter som inte ska finnas i test. database.* sätts om av sanitize,
# auth_signup.* är inställningar trots att "password" står i namnet.
CLEAR_SECRETS_SQL = """
DELETE FROM ir_config_parameter
 WHERE key ~* '(api[._]?key|token|secret|password|private_key|webhook)'
   AND key NOT LIKE 'database.%' AND key NOT LIKE 'auth_signup.%';
UPDATE ir_mail_server SET smtp_pass = NULL;
DO $$ BEGIN
  IF to_regclass('public.fetchmail_server') IS NOT NULL THEN
    UPDATE fetchmail_server SET password = NULL;
  END IF;
END $$;
"""

# Körs med python3 i testets Odoo-container: versionen enligt koden, skriven som i databasen.
CODE_VERSIONS_SCRIPT = """
import json
from odoo.tools import config
config.parse_config(["--config", {config!r}])
from odoo.modules.module import Manifest
found = {{name: Manifest.for_addon(name, display_warning=False) for name in {names!r}}}
print({prefix!r} + json.dumps({{name: manifest and manifest["version"] for name, manifest in found.items()}}))
"""

logger = logging.getLogger("clio-odoo-test")

LoadError = acceptance.AcceptanceError


def use_test_containers() -> None:
    """Pekar kopieringsverktyget på testets containrar och vägrar om de inte är testets."""
    for name in (TEST_ODOO, TEST_DB, TEST_PROXY):
        label = acceptance._run(["docker", "inspect", "-f",
                                 '{{index .Config.Labels "com.docker.compose.project"}}', name]).strip()
        if label != isolation.PROJECT:
            raise LoadError(f"{name} hör inte till {isolation.PROJECT}")
    acceptance.ODOO_CONTAINER = TEST_ODOO
    acceptance.DB_CONTAINER = TEST_DB


def latest_dump(database: str, backup_root: Path) -> Path:
    dumps = sorted(backup_root.glob(f"postgres/*/{database}.sql.gz"), key=lambda path: path.parent.name)
    if not dumps:
        raise LoadError(f"ingen säkerhetskopia av {database!r} i {backup_root}")
    return dumps[-1]


def make_plan(database: str, user: str) -> dict:
    """Läsande kontroller för en databas."""
    hidden = acceptance.target_name(database, HIDDEN_SUFFIX)
    dump = latest_dump(database, BACKUP_ROOT)
    filestore = BACKUP_ROOT / "filestore" / database
    if not filestore.is_dir():
        raise LoadError(f"filestore för {database!r} saknas i säkerhetskopian")
    template = acceptance._database_info(user, "postgres")
    return {
        "name": database, "target": hidden, "user": user, "dump": dump, "filestore": filestore,
        "collate": template[1], "ctype": template[2],
        "exists": acceptance._database_info(user, database) is not None,
        "target_exists": acceptance._database_info(user, hidden) is not None,
    }


def restore_database(plan: dict) -> None:
    command = ["docker", "exec", "-i", TEST_DB, "psql", "-X", "-q", "-v", "ON_ERROR_STOP=1",
               "-U", plan["user"], "-d", plan["target"]]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL) as restore:
        with gzip.open(plan["dump"], "rb") as dump:
            try:
                shutil.copyfileobj(dump, restore.stdin)
                restore.stdin.close()
            except BrokenPipeError:
                logger.error("psql avbröt återställningen")
        code = restore.wait(timeout=acceptance.LONG_TIMEOUT)
    if code:
        raise LoadError(f"återställningen misslyckades (psql={code})")


def copy_filestore(plan: dict) -> None:
    # Under det dolda namnet, så att -u läser och skriver i samma mapp. Flyttas av publish_as.
    target = f"{acceptance.FILESTORE_ROOT}/{plan['target']}"
    acceptance._run(["docker", "exec", TEST_ODOO, "rm", "-rf", "--", target])
    acceptance._run(["docker", "exec", TEST_ODOO, "mkdir", "-p", "--", target])
    with subprocess.Popen(["tar", "-C", str(plan["filestore"]), "-cf", "-", "."],
                          stdout=subprocess.PIPE) as pack:
        unpack = subprocess.run(["docker", "exec", "-i", TEST_ODOO, "tar", "-C", target, "-xf", "-"],
                                stdin=pack.stdout, timeout=acceptance.LONG_TIMEOUT)
        pack.stdout.close()
        code = pack.wait(timeout=acceptance.SHORT_TIMEOUT)
    if code or unpack.returncode:
        raise LoadError(f"filestore kunde inte kopieras (tar={code}, {unpack.returncode})")


def clear_secrets(plan: dict) -> None:
    acceptance._psql(plan["user"], CLEAR_SECRETS_SQL, plan["target"])


def code_versions(names: list) -> dict:
    """{modul: version i testets kod}, None för en modul vars kod saknas."""
    script = CODE_VERSIONS_SCRIPT.format(
        config=acceptance.ODOO_CONFIG, names=names, prefix=acceptance.RESULT_PREFIX)
    output = acceptance._run(["docker", "exec", "-i", TEST_ODOO, "python3", "-"], input_text=script)
    for line in output.splitlines():
        if line.startswith(acceptance.RESULT_PREFIX):
            return json.loads(line[len(acceptance.RESULT_PREFIX):])
    raise LoadError("kunde inte läsa modulversionerna ur testets kod")


def outdated_modules(plan: dict) -> list:
    """Installerade moduler vars version i databasen skiljer sig från kodens."""
    rows = acceptance._psql(plan["user"], (
        "SELECT name, latest_version FROM ir_module_module WHERE state = 'installed' ORDER BY name;"
    ), plan["target"])
    installed = dict(row.split("|", 1) for row in rows)
    code = code_versions(list(installed))
    missing = [name for name in installed if not code.get(name)]
    if missing:
        logger.warning("%s: installerade moduler utan kod i test: %s", plan["name"], ", ".join(missing))
    return [name for name, version in installed.items() if code.get(name) and code[name] != version]


def upgrade_outdated(plan: dict) -> None:
    """Säkerhetskopian kan vara äldre än koden. -u kan slå på cron och skapa parametrar."""
    modules = outdated_modules(plan)
    if not modules:
        return
    logger.info("%s: -u %s (gamla: %s)", plan["name"], release.UPGRADE_TARGET, ",".join(modules))
    release.upgrade(TEST_ODOO, plan["target"])
    acceptance.neutralize(plan)
    clear_secrets(plan)


def set_graph_password(plan: dict) -> None:
    """Testets Neo4j har eget lösenord. Sätts bara där modulen finns."""
    password = json.loads(SECRETS_FILE.read_text(encoding="utf-8"))["graph"]
    if not password.replace("-", "").replace("_", "").isalnum():
        raise LoadError("oväntade tecken i testets Neo4j-lösenord")
    acceptance._psql(plan["user"], (
        "INSERT INTO ir_config_parameter (key, value) "
        f"SELECT '{NEO4J_PARAMETER}', '{password}' WHERE EXISTS (SELECT 1 FROM ir_module_module "
        "WHERE name = 'examensbyran_family_tree' AND state = 'installed');"
    ), plan["target"])


def publish_as(plan: dict) -> None:
    """Ger den färdiga databasen sitt riktiga namn och gör den synlig för Odoo."""
    published = f"{acceptance.FILESTORE_ROOT}/{plan['name']}"
    hidden = f"{acceptance.FILESTORE_ROOT}/{plan['target']}"
    acceptance._run(["docker", "exec", TEST_ODOO, "rm", "-rf", "--", published])
    acceptance._run(["docker", "exec", TEST_ODOO, "mv", "--", hidden, published])
    acceptance._psql(plan["user"], f'ALTER DATABASE "{plan["target"]}" RENAME TO "{plan["name"]}";')
    acceptance.publish({**plan, "target": plan["name"]})


def missing_files(plan: dict) -> int:
    """Bilagor som databasen pekar på men som saknas i filestore."""
    names = acceptance._psql(
        plan["user"], "SELECT DISTINCT store_fname FROM ir_attachment WHERE store_fname IS NOT NULL;",
        plan["name"])
    script = f'cd "{acceptance.FILESTORE_ROOT}/{plan["name"]}" && while read f; do [ -f "$f" ] || echo "$f"; done'
    output = acceptance._run(["docker", "exec", "-i", TEST_ODOO, "sh", "-c", script],
                             input_text="".join(f"{name}\n" for name in names))
    return len(output.splitlines())


def load(plan: dict, keep_logins: tuple, base_url: str) -> dict:
    if plan["exists"]:
        acceptance._psql(plan["user"], f'DROP DATABASE "{plan["name"]}" WITH (FORCE);')
    steps = (
        ("skapar dold databas", acceptance.create_hidden_database),
        ("återställer säkerhetskopian", restore_database),
        ("kopierar filestore", copy_filestore),
        ("neutraliserar", acceptance.neutralize),
        ("rensar hemligheter", clear_secrets),
        ("uppgraderar det som är äldre än koden", upgrade_outdated),
    )
    for label, step in steps:
        logger.info("%s: %s", plan["name"], label)
        step(plan)
    logger.info("%s: byter lösenord och verifierar", plan["name"])
    result = acceptance.sanitize_in_odoo(plan, keep_logins, base_url)
    if result.get("problems"):
        raise LoadError("; ".join(result["problems"]))
    set_graph_password(plan)
    publish_as(plan)
    result["missing_files"] = missing_files(plan)
    return result


def test_url() -> str:
    """Testets adress, ur proxyns publicerade port."""
    binding = json.loads(acceptance._run(
        ["docker", "inspect", "-f", "{{json .NetworkSettings.Ports}}", TEST_PROXY]))["80/tcp"][0]
    return f"http://{binding['HostIp']}:{binding['HostPort']}"


def _parse_arguments(argv: list) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Fyll testmiljön ur säkerhetskopian")
    parser.add_argument("--db", required=True, action="append", help="Databas, kan upprepas")
    parser.add_argument("--run", action="store_true", help="Kör skarpt (default: torrkörning)")
    parser.add_argument("--replace", action="store_true", help="Ersätt databaser som redan finns i test")
    return parser.parse_args(argv)


def _prepare(args: argparse.Namespace) -> tuple:
    use_test_containers()
    keep_logins = acceptance.load_keep_logins()
    user = acceptance._run(["docker", "exec", TEST_DB, "printenv", "POSTGRES_USER"]).strip()
    plans = [make_plan(database, user) for database in args.db]
    for plan in plans:
        note = " (finns i test, kräver --replace)" if plan["exists"] else ""
        print(f"{plan['name']}: säkerhetskopian från {plan['dump'].parent.name}{note}")
    return keep_logins, plans


def run(args: argparse.Namespace) -> None:
    keep_logins, plans = _prepare(args)
    if not args.run:
        print("TORRKÖRNING — inget ändrat. Lägg till --run.")
        return
    existing = [plan["name"] for plan in plans if plan["exists"]]
    if existing and not args.replace:
        raise LoadError(f"finns redan i test: {', '.join(existing)}. Lägg till --replace")
    # Riktig data laddas bara in i en miljö som bevisligen är isolerad.
    if isolation.check() != 0:
        raise LoadError("testmiljön är inte isolerad, inget laddat")
    url = test_url()
    for plan in plans:
        result = load(plan, keep_logins, url)
        print(f"\nKlar: {plan['name']} ({plan['dump'].parent.name})")
        print(f"  Behöll lösenordet: {', '.join(result['kept'])}")
        print(f"  Slumpade lösenord: {result['scrambled']} konton")
        print(f"  Saknade bilagor: {result['missing_files']}")


def main(argv: list = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = _parse_arguments(argv)
    try:
        run(args)
    except (LoadError, release.ReleaseError, isolation.CheckError, OSError, KeyError, ValueError,
            subprocess.TimeoutExpired) as error:
        logger.error("%s", error)
        logger.error("En påbörjad databas ligger kvar dold. Kör då om med --run --replace.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
