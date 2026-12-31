"""
make_test_stack.py
Skapar testmiljön för Odoo 19 utifrån produktionens compose-fil. Körs på servern.

Usage:
    python3 make_test_stack.py --bind IP [--port 8179] [--run]

Default: torrkörning (bara läsningar). --run hämtar repona och skriver stacken
i ~/odoo19-test/. Skriptet startar inga containrar och rör inte produktionen.

Valfri fil ~/odoo19-test/sources.json för mappar som inte är git-repon på servern:
    {"/sökväg/i/prod": {"repo": "git-url", "branch": "19.0", "subdir": "modul"}}
"""

import argparse
import configparser
import io
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

PROD_STACK = Path(os.environ.get("ODOO_PROD_STACK", "/opt/odoo19"))
TEST_ROOT = Path(os.environ.get("ODOO_TEST_ROOT", str(Path.home() / "odoo19-test")))
DEFAULT_PORT = 8179
PROXY_IMAGE = "nginx:1.28-alpine"
TEST_IMAGE = "odoo19-test-odoo"
INTERNAL_NETWORK = "intern"
EDGE_NETWORK = "front"
GIT_TIMEOUT = 600
# Utan isolated får värddatorn en adress på det interna nätet, och då når testet serverns egna tjänster.
ISOLATED_NETWORK = {"internal": True,
                    "driver_opts": {"com.docker.network.bridge.gateway_mode_ipv4": "isolated"}}
# Våra egna ägare på GitHub. Andras repon står kvar på samma commit som prod.
OWN_OWNERS = ("FredrikArvas", "Examensbyran", "08arvasi")

NGINX_CONFIG = """server {
    listen 80;
    client_max_body_size 200m;
    location / {
        proxy_pass http://odoo:8069;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Host $http_host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 720s;
    }
}
map $http_upgrade $connection_upgrade {
    default upgrade;
    ''      close;
}
"""

logger = logging.getLogger("clio-odoo-test")


class StackError(Exception):
    """Ett steg misslyckades. Meddelandet får aldrig innehålla hemligheter."""


def _git(*arguments: str) -> str:
    result = subprocess.run(
        ["git", *arguments], capture_output=True, text=True,
        encoding="utf-8", timeout=GIT_TIMEOUT,
    )
    if result.returncode != 0:
        lines = result.stderr.strip().splitlines()
        raise StackError(f"git {arguments[-1]}: {strip_credentials(lines[-1]) if lines else 'fel'}")
    return result.stdout.strip()


def strip_credentials(text: str) -> str:
    """Tar bort användare och token ur http-adresser."""
    return re.sub(r"(https?://)[^/@\s]+@", r"\1", text)


def bind_mounts(compose: dict) -> list:
    """(värdsökväg, resten) för odoo-tjänstens mappar från värddatorn."""
    mounts = []
    for volume in compose["services"]["odoo"]["volumes"]:
        source, _, rest = volume.partition(":")
        if source.startswith("/"):
            mounts.append((source, rest))
    return mounts


def is_own_repo(origin: str) -> bool:
    match = re.search(r"github[^:/]*[:/]([^/]+)/", origin)
    return bool(match) and match.group(1) in OWN_OWNERS


def plan_source(source: str, overrides: dict) -> dict:
    """Vilket repo som ska klonas för en prodmapp, och vilken undermapp som monteras."""
    if source in overrides:
        entry = overrides[source]
        name = Path(entry["repo"].rstrip("/")).name.removesuffix(".git")
        return {"clone_from": entry["repo"], "origin": entry["repo"],
                "branch": entry["branch"], "name": name, "subdir": entry.get("subdir", "")}
    try:
        top = _git("-C", source, "rev-parse", "--show-toplevel")
        branch = _git("-C", top, "branch", "--show-current")
        origin = _git("-C", top, "remote", "get-url", "origin")
    except StackError as error:
        raise StackError(f"{source} kan inte hämtas ur git, lägg den i sources.json ({error})") from error
    subdir = os.path.relpath(source, top)
    return {"clone_from": top, "origin": strip_credentials(origin), "branch": branch if is_own_repo(origin) else "",
            "name": re.sub(r"[^A-Za-z0-9_.-]+", "_", os.path.relpath(top, Path.home())),
            "subdir": "" if subdir == "." else subdir}


def test_path(plan: dict) -> Path:
    return TEST_ROOT / "addons" / plan["name"] / plan["subdir"]


def fetch_repo(plan: dict) -> str:
    """Klonar vid behov och ställer repot på origins gren. Returnerar en statusrad."""
    target = TEST_ROOT / "addons" / plan["name"]
    if not target.exists():
        _git("clone", "-q", "--no-hardlinks", plan["clone_from"], str(target))
        _git("-C", str(target), "remote", "set-url", "origin", plan["origin"])
    note = ""
    try:
        _git("-C", str(target), "fetch", "-q", "origin")
        if plan["branch"]:
            _git("-C", str(target), "checkout", "-q", "-B", plan["branch"], f"origin/{plan['branch']}")
    except StackError as error:
        note = f"  VARNING: står kvar på prods commit ({error})"
    return f"{plan['name']} {_git('-C', str(target), 'log', '-1', '--format=%h')}{note}"


def build_compose(prod: dict, plans: dict, bind: str, port: int) -> dict:
    """Testets compose. plans: {prodmapp: plan}. Inget får peka på prods mappar."""
    services = prod["services"]
    volumes = []
    for volume in services["odoo"]["volumes"]:
        source, _, rest = volume.partition(":")
        if source in plans:
            volume = f"{test_path(plans[source]).as_posix()}:{rest}"
        volumes.append(volume)
    common = {"restart": "unless-stopped", "networks": [INTERNAL_NETWORK]}
    odoo = {**common, "build": ".", "image": TEST_IMAGE, "depends_on": ["db"],
            "env_file": "odoo.env", "volumes": volumes}
    database = {**common, "image": services["db"]["image"], "env_file": "db.env",
                "volumes": ["db-data:/var/lib/postgresql/data"]}
    graph = {**common, "image": services["neo4j-family"]["image"], "env_file": "neo4j.env",
             "environment": services["neo4j-family"].get("environment", {}),
             "volumes": ["neo4j-family-data:/data"]}
    proxy = {"image": PROXY_IMAGE, "restart": "unless-stopped", "depends_on": ["odoo"],
             "ports": [f"{bind}:{port}:80"], "networks": [INTERNAL_NETWORK, EDGE_NETWORK],
             "volumes": ["./nginx.conf:/etc/nginx/conf.d/default.conf:ro"]}
    return {
        "name": "odoo19-test",
        "services": {"odoo": odoo, "db": database, "neo4j-family": graph, "proxy": proxy},
        "networks": {INTERNAL_NETWORK: ISOLATED_NETWORK, EDGE_NETWORK: {}},
        "volumes": {"odoo-data": {}, "db-data": {}, "neo4j-family-data": {}},
    }


def build_odoo_config(prod_text: str, database_password: str, master_password: str) -> str:
    """Prods odoo.conf med egna lösenord och valbar databas."""
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(prod_text)
    options = parser["options"]
    options["db_password"] = database_password
    options["admin_passwd"] = master_password
    options["list_db"] = "True"
    options["dbfilter"] = ".*"
    output = io.StringIO()
    parser.write(output)
    return output.getvalue()


def load_secrets(path: Path) -> dict:
    """Testets egna lösenord. Skapas en gång och återanvänds sedan."""
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    values = {name: secrets.token_urlsafe(24) for name in ("database", "master", "graph")}
    path.write_text(json.dumps(values), encoding="utf-8")
    path.chmod(0o600)
    return values


def _write(path: Path, text: str, mode: int = 0o644) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)


def write_stack(compose: dict) -> None:
    stack = TEST_ROOT / "stack"
    (stack / "config").mkdir(parents=True, exist_ok=True)
    values = load_secrets(stack / "secrets.json")
    prod_config = (PROD_STACK / "config" / "odoo.conf").read_text(encoding="utf-8")
    _write(stack / "config" / "odoo.conf",
           build_odoo_config(prod_config, values["database"], values["master"]))
    _write(stack / "odoo.env", "# Inga hemligheter från prod här.\n", 0o600)
    _write(stack / "db.env", "POSTGRES_DB=postgres\nPOSTGRES_USER=odoo\n"
                             f"POSTGRES_PASSWORD={values['database']}\n", 0o600)
    _write(stack / "neo4j.env", f"NEO4J_AUTH=neo4j/{values['graph']}\n", 0o600)
    _write(stack / "nginx.conf", NGINX_CONFIG)
    shutil.copyfile(PROD_STACK / "Dockerfile", stack / "Dockerfile")
    _write(stack / "docker-compose.yml", yaml.safe_dump(compose, sort_keys=False))


def _parse_arguments(argv: list) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Skapa testmiljön för Odoo 19")
    parser.add_argument("--bind", required=True, help="Adress porten binds till (Tailscale)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--run", action="store_true", help="Skriv filer (default: torrkörning)")
    return parser.parse_args(argv)


def main(argv: list = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    os.umask(0o022)  # containern måste kunna läsa koden
    args = _parse_arguments(argv)
    try:
        if args.bind in ("0.0.0.0", "::", ""):
            raise StackError("porten får inte bindas till alla nätverkskort")
        prod = yaml.safe_load((PROD_STACK / "docker-compose.yml").read_text(encoding="utf-8"))
        sources_file = TEST_ROOT / "sources.json"
        overrides = json.loads(sources_file.read_text(encoding="utf-8")) if sources_file.exists() else {}
        plans = {source: plan_source(source, overrides) for source, _ in bind_mounts(prod)}
        for source, plan in plans.items():
            print(f"{source} -> {test_path(plan)} [{plan['branch'] or 'fast commit'}]")
        if not args.run:
            print("TORRKÖRNING — inget ändrat. Lägg till --run.")
            return 0
        (TEST_ROOT / "addons").mkdir(parents=True, exist_ok=True)
        for plan in {plan["name"]: plan for plan in plans.values()}.values():
            print(fetch_repo(plan))
        write_stack(build_compose(prod, plans, args.bind, args.port))
    except (StackError, OSError, KeyError, ValueError, subprocess.TimeoutExpired) as error:
        logger.error("%s", error)
        return 1
    print(f"\nKlar. Starta: cd {TEST_ROOT / 'stack'} && docker compose up -d --build")
    return 0


if __name__ == "__main__":
    sys.exit(main())
