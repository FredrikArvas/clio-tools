"""
release.py
Testsidan av flödet: hämta ny kod till test, uppgradera, och godkänn det som provats.
Körs på servern. Skriver aldrig i produktionen.

Usage:
    python release.py uppdatera [--run]
    python release.py godkann [--run]

Default: torrkörning. Ändringar räknas mot den commit som prod står på, så samma moduler
uppgraderas här som sedan vid driftsättning.
"""

import argparse
import json
import logging
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import yaml

import check_isolation as isolation
import make_test_stack as stack

TEST_ODOO = f"{isolation.PROJECT}-odoo-1"
TEST_DB = f"{isolation.PROJECT}-db-1"
ODOO_CONFIG = "/etc/odoo/odoo.conf"
UPDATE_FILE = stack.TEST_ROOT / "last_update.json"
APPROVED_FILE = stack.TEST_ROOT / "approved.json"
# Fel som fanns redan före uppgraderingen. En textbit per rad. De skrivs ut men stoppar inte.
KNOWN_ERRORS_FILE = stack.TEST_ROOT / "known_errors.txt"
NAME_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
ERROR_PATTERN = re.compile(r" (ERROR|CRITICAL) |^Traceback ")
COMMAND_TIMEOUT = 300
UPGRADE_TIMEOUT = 3600

logger = logging.getLogger("clio-odoo-test")


class ReleaseError(Exception):
    """Ett steg misslyckades."""


def run_command(command: list, timeout: int = COMMAND_TIMEOUT) -> str:
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=timeout)
    if result.returncode != 0:
        lines = (result.stderr or result.stdout).strip().splitlines()
        raise ReleaseError(f"{' '.join(command[:5])}: {lines[-1][:300] if lines else 'fel'}")
    return result.stdout


def load_repos() -> list:
    """Repona bakom prods mappar: ett per repo, med mapparna som monteras ur det."""
    prod = yaml.safe_load((stack.PROD_STACK / "docker-compose.yml").read_text(encoding="utf-8"))
    sources_file = stack.TEST_ROOT / "sources.json"
    overrides = json.loads(sources_file.read_text(encoding="utf-8")) if sources_file.exists() else {}
    repos = {}
    for source, _ in stack.bind_mounts(prod):
        plan = stack.plan_source(source, overrides)
        repo = repos.setdefault(plan["name"], {
            "name": plan["name"], "plan": plan, "mounts": [],
            "test": stack.TEST_ROOT / "addons" / plan["name"],
            "prod": None if source in overrides else Path(plan["clone_from"]),
        })
        repo["mounts"].append(stack.test_path(plan))
    return list(repos.values())


def head(path: Path) -> str:
    return stack._git("-C", str(path), "rev-parse", "HEAD")


def is_ancestor(path: Path, older: str, newer: str) -> bool:
    result = subprocess.run(["git", "-C", str(path), "merge-base", "--is-ancestor", older, newer],
                            capture_output=True, timeout=COMMAND_TIMEOUT)
    return result.returncode == 0


def changed_modules(repo: dict, base: str, new: str) -> list:
    """Moduler under en monterad mapp med ändrade filer mellan två commits."""
    files = stack._git("-C", str(repo["test"]), "diff", "--name-only", base, new).splitlines()
    modules = set()
    for name in files:
        for folder in (repo["test"] / name).parents:
            if folder == repo["test"].parent:
                break
            if (folder / "__manifest__.py").exists():
                if any(folder == mount or mount in folder.parents for mount in repo["mounts"]):
                    modules.add(folder.name)
                break
    return sorted(modules)


def databases(container: str) -> list:
    """Databaser som Odoo ser, alltså de som ägs av dess egen användare."""
    return run_command(["docker", "exec", container, "psql", "-U", "odoo", "-d", "postgres", "-tAc",
                        "SELECT datname FROM pg_database WHERE NOT datistemplate AND datname <> 'postgres' "
                        "AND pg_get_userbyid(datdba) = current_user ORDER BY 1"]).split()


def installed_modules(container: str, database: str, modules: list) -> list:
    valid = [name for name in modules if NAME_PATTERN.match(name)]
    if not valid:
        return []
    names = ",".join(f"'{name}'" for name in valid)
    return run_command(["docker", "exec", container, "psql", "-U", "odoo", "-d", database, "-tAc",
                        "SELECT name FROM ir_module_module WHERE state = 'installed' "
                        f"AND name IN ({names}) ORDER BY 1"]).split()


def known_errors() -> list:
    if not KNOWN_ERRORS_FILE.exists():
        return []
    lines = KNOWN_ERRORS_FILE.read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.startswith("#")]


def split_errors(output: str) -> tuple:
    """(nya fel, kända fel) i en uppgraderingslogg."""
    errors = [line for line in output.splitlines() if ERROR_PATTERN.search(line)]
    known = known_errors()
    old = [line for line in errors if any(text in line for text in known)]
    return [line for line in errors if line not in old], old


def upgrade(container: str, database: str, modules: list) -> None:
    """odoo -u. Fel i loggen räknas som fel även när slutkoden är 0."""
    result = subprocess.run(
        ["docker", "exec", container, "odoo", "--config", ODOO_CONFIG, "-d", database,
         "-u", ",".join(modules), "--stop-after-init", "--no-http"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=UPGRADE_TIMEOUT)
    errors, old = split_errors(result.stdout + result.stderr)
    if old:
        logger.warning("%s: %d kända fel i loggen", database, len(old))
    if result.returncode != 0 or errors:
        for line in errors[:10]:
            logger.error("%s", line[:300])
        raise ReleaseError(f"uppgraderingen av {database} misslyckades (slutkod {result.returncode})")


def _upgrade_test(modules: list) -> dict:
    """Uppgraderar testets databaser och neutraliserar dem igen. -u kan slå på cron."""
    upgraded = {}
    for database in databases(TEST_DB):
        present = installed_modules(TEST_DB, database, modules)
        if not present:
            continue
        logger.info("%s: -u %s", database, ",".join(present))
        try:
            upgrade(TEST_ODOO, database, present)
        finally:
            run_command(["docker", "exec", TEST_ODOO, "odoo", "neutralize", "--config", ODOO_CONFIG,
                         "-d", database], timeout=UPGRADE_TIMEOUT)
        upgraded[database] = present
    return upgraded


def update(repos: list, is_run: bool) -> None:
    if is_run:
        for repo in repos:
            print(stack.fetch_repo(repo["plan"]))
    heads, modules = {}, set()
    for repo in repos:
        heads[repo["name"]] = head(repo["test"])
        if repo["prod"] is None:
            continue
        base = head(repo["prod"])
        if base == heads[repo["name"]]:
            continue
        if not is_ancestor(repo["test"], base, heads[repo["name"]]):
            print(f"VARNING {repo['name']}: prod har commits som test saknar, pusha dem först")
            continue
        found = changed_modules(repo, base, heads[repo["name"]])
        modules.update(found)
        print(f"{repo['name']}: {base[:7]} -> {heads[repo['name']][:7]} {', '.join(found) or '(inga moduler)'}")
    if not is_run:
        print("TORRKÖRNING — visar testets nuvarande kod. --run hämtar ny kod och uppgraderar.")
        return
    record = {"time": datetime.now().isoformat(timespec="seconds"), "heads": heads, "ok": False}
    UPDATE_FILE.write_text(json.dumps(record), encoding="utf-8")
    record["upgraded"] = _upgrade_test(sorted(modules))
    run_command(["docker", "restart", TEST_ODOO])
    UPDATE_FILE.write_text(json.dumps({**record, "ok": True}, indent=1), encoding="utf-8")
    print(f"\nKlart. Uppgraderat: {record['upgraded'] or 'inget'}. Prova i test, kör sedan godkann --run.")


def approve(repos: list, is_run: bool) -> None:
    """Sparar commitarna som gick igenom uppdatera och fortfarande står i test."""
    if not UPDATE_FILE.exists():
        raise ReleaseError("kör uppdatera --run först")
    record = json.loads(UPDATE_FILE.read_text(encoding="utf-8"))
    if not record.get("ok"):
        raise ReleaseError("senaste uppdatera misslyckades, inget att godkänna")
    moved = [repo["name"] for repo in repos if head(repo["test"]) != record["heads"].get(repo["name"])]
    if moved:
        raise ReleaseError(f"koden i test har ändrats sedan uppdatera: {', '.join(moved)}")
    print(f"Godkänner uppdateringen från {record['time']}: {record.get('upgraded') or 'inga moduler'}")
    if not is_run:
        print("TORRKÖRNING — lägg till --run.")
        return
    APPROVED_FILE.write_text(json.dumps(
        {**record, "approved": datetime.now().isoformat(timespec="seconds")}, indent=1), encoding="utf-8")
    print("Godkänt. Se vad som skulle driftsättas: python deploy.py")


def main(argv: list = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="Uppdatera och godkänn i test")
    parser.add_argument("command", choices=("uppdatera", "godkann"))
    parser.add_argument("--run", action="store_true", help="Kör skarpt (default: torrkörning)")
    args = parser.parse_args(argv)
    try:
        action = update if args.command == "uppdatera" else approve
        action(load_repos(), args.run)
    except (ReleaseError, stack.StackError, OSError, KeyError, ValueError,
            subprocess.TimeoutExpired) as error:
        logger.error("%s", error)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
