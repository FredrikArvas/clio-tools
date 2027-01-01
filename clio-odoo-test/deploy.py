"""
deploy.py
driftsätt: flyttar produktionen till exakt de commits som godkänts i test. Körs på servern.

Usage:
    python deploy.py          # torrkörning: visar vad som skulle hända
    python deploy.py --run    # säkerhetskopia, ny kod, -u, versionskontroll, omstart

Ordning vid --run: allt kontrolleras först, sedan dumpas berörda databaser, koden flyttas
med fast-forward, modulerna uppgraderas och versionen kontrolleras. Odoo startas om bara
om allt gick bra. Inget rullas tillbaka automatiskt.
"""

import argparse
import ast
import gzip
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

import release
import make_test_stack as stack

PROD_ODOO = "odoo19-odoo-1"
PROD_DB = "odoo19-db-1"
BACKUP_ROOT = Path(os.environ.get("ODOO_BACKUP_ROOT", "/mnt/wde2/Dropbox/backup/elitedeskgpu"))
# Kopior och testdatabaser uppgraderas inte.
COPY_PATTERN = re.compile(r"_(acc|ci|test|t[0-9]+)$")
SERIES = "19.0"
HEALTH_ATTEMPTS = 30

logger = logging.getLogger("clio-odoo-test")


def repo_problem(repo: dict, current: str, target: str) -> str:
    """Varför repot inte kan flyttas, eller tom sträng."""
    if not release.is_ancestor(repo["test"], current, target):
        return "prod har commits som inte ingår i det godkända"
    if stack._git("-C", str(repo["prod"]), "status", "--porcelain", "--untracked-files=no"):
        return "prod har ändrade filer som inte är committade"
    if stack._git("-C", str(repo["prod"]), "branch", "--show-current") != repo["plan"]["branch"]:
        return "prod står på en annan gren än test"
    return ""


def plan_moves(repos: list, approved: dict) -> list:
    """Repon där godkänd commit skiljer sig från prods. Repon på fast commit rörs inte."""
    moves = []
    for repo in repos:
        target = approved["heads"].get(repo["name"])
        if repo["prod"] is None or not target or not repo["plan"]["branch"]:
            continue
        current = release.head(repo["prod"])
        # Har prod redan det godkända, eller nyare, finns inget att göra.
        if current == target or release.is_ancestor(repo["test"], target, current):
            continue
        problem = repo_problem(repo, current, target)
        modules = [] if problem else release.changed_modules(repo, current, target)
        moves.append({"repo": repo, "from": current, "to": target,
                      "modules": modules, "problem": problem})
    return moves


def plan_upgrades(modules: list) -> dict:
    """{databas: installerade, ändrade moduler}. I de databaserna körs -u base."""
    upgrades = {}
    for database in release.databases(PROD_DB):
        if COPY_PATTERN.search(database):
            continue
        present = release.installed_modules(PROD_DB, database, modules)
        if present:
            upgrades[database] = present
    return upgrades


def show(moves: list, upgrades: dict, approved: dict, unmanaged: list) -> None:
    print(f"Godkänt {approved['approved']}")
    for move in moves:
        note = f"  STOPP: {move['problem']}" if move["problem"] else ""
        print(f"  {move['repo']['name']}: {move['from'][:7]} -> {move['to'][:7]}{note}")
    for database, modules in upgrades.items():
        tested = set(approved.get("upgraded", {}).get(database, []))
        untested = sorted(set(modules) - tested)
        note = f"  (INTE provat i test: {', '.join(untested)})" if untested else ""
        print(f"  -u {release.UPGRADE_TARGET} i {database}, ändrade: {', '.join(modules)}{note}")
    if unmanaged:
        print(f"  Hanteras för hand (ingen git i prod): {', '.join(unmanaged)}")


def backup_databases(databases: list, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=False)
    for database in databases:
        path = folder / f"{database}.sql.gz"
        with subprocess.Popen(["docker", "exec", PROD_DB, "pg_dump", "-U", "odoo", database],
                              stdout=subprocess.PIPE) as dump:
            with gzip.open(path, "wb") as output:
                shutil.copyfileobj(dump.stdout, output)
            code = dump.wait(timeout=release.UPGRADE_TIMEOUT)
        if code:
            raise release.ReleaseError(f"säkerhetskopian av {database} misslyckades, inget ändrat")
        logger.info("säkerhetskopia: %s", path)


def move_code(moves: list) -> None:
    for move in moves:
        path = str(move["repo"]["prod"])
        stack._git("-C", path, "fetch", "-q", "origin")
    for move in moves:
        path = str(move["repo"]["prod"])
        stack._git("-C", path, "merge", "--ff-only", "-q", move["to"])
        logger.info("%s står på %s", move["repo"]["name"], move["to"][:7])


def expected_version(manifest: str) -> str:
    version = ast.literal_eval(manifest).get("version", "1.0")
    return version if version.startswith(f"{SERIES}.") else f"{SERIES}.{version}"


def manifest_of(moves: list, module: str) -> str:
    for move in moves:
        for mount in move["repo"]["mounts"]:
            relative = mount.relative_to(move["repo"]["test"])
            folder = move["repo"]["prod"] / relative
            for path in (folder / module / "__manifest__.py", folder / "__manifest__.py"):
                if path.exists() and path.parent.name == module:
                    return path.read_text(encoding="utf-8")
    return ""


def wrong_versions(moves: list, upgrades: dict) -> list:
    wrong = []
    for database, modules in upgrades.items():
        for module in modules:
            manifest = manifest_of(moves, module)
            if not manifest:
                continue
            actual = release.run_command(
                ["docker", "exec", PROD_DB, "psql", "-U", "odoo", "-d", database, "-tAc",
                 f"SELECT latest_version FROM ir_module_module WHERE name = '{module}'"]).strip()
            if actual != expected_version(manifest):
                wrong.append(f"{database}/{module}: {actual}, väntat {expected_version(manifest)}")
    return wrong


def restart_and_check() -> None:
    release.run_command(["docker", "restart", PROD_ODOO])
    port = release.run_command(["docker", "port", PROD_ODOO, "8069/tcp"]).split()[0].rsplit(":", 1)[1]
    for _ in range(HEALTH_ATTEMPTS):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/web/health", timeout=10) as answer:
                if answer.status == 200:
                    return
        except OSError as error:
            logger.info("väntar på Odoo (%s)", type(error).__name__)
        time.sleep(2)
    raise release.ReleaseError("Odoo svarar inte efter omstarten")


def deploy(moves: list, upgrades: dict) -> None:
    folder = BACKUP_ROOT / "predeploy" / datetime.now().strftime("%Y-%m-%d_%H%M%S")
    backup_databases(list(upgrades), folder)
    previous = {str(move["repo"]["prod"]): move["from"] for move in moves}
    (folder / "previous_commits.json").write_text(json.dumps(previous, indent=1), encoding="utf-8")
    try:
        os.umask(0o022)  # containern måste kunna läsa koden
        move_code(moves)
        for database, modules in upgrades.items():
            logger.info("%s: -u %s (ändrade: %s)", database, release.UPGRADE_TARGET, ",".join(modules))
            release.upgrade(PROD_ODOO, database)
        wrong = wrong_versions(moves, upgrades)
        if wrong:
            raise release.ReleaseError("fel version efter -u: " + "; ".join(wrong))
        restart_and_check()
    except (release.ReleaseError, stack.StackError, OSError, subprocess.TimeoutExpired):
        logger.error("Driftsättningen avbröts. Tidigare commits och databasdumpar: %s", folder)
        raise
    print(f"\nDriftsatt. Säkerhetskopia: {folder}")


def main(argv: list = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="Driftsätt godkända commits i produktion")
    parser.add_argument("--run", action="store_true", help="Kör skarpt (default: torrkörning)")
    args = parser.parse_args(argv)
    try:
        if not release.APPROVED_FILE.exists():
            raise release.ReleaseError("inget är godkänt, kör release.py godkann --run")
        approved = json.loads(release.APPROVED_FILE.read_text(encoding="utf-8"))
        repos = release.load_repos()
        moves = plan_moves(repos, approved)
        if not moves:
            print("Prod står redan på det godkända.")
            return 0
        upgrades = plan_upgrades(sorted({name for move in moves for name in move["modules"]}))
        show(moves, upgrades, approved, [repo["name"] for repo in repos if repo["prod"] is None])
        if any(move["problem"] for move in moves):
            raise release.ReleaseError("minst ett repo kan inte flyttas, inget ändrat")
        if not args.run:
            print("TORRKÖRNING — inget ändrat. Lägg till --run.")
            return 0
        deploy(moves, upgrades)
    except (release.ReleaseError, stack.StackError, OSError, KeyError, ValueError,
            subprocess.TimeoutExpired) as error:
        logger.error("%s", error)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
