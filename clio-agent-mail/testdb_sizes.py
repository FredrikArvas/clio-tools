"""Storlekar på testmiljöns databaser, för Clio Cockpit.

Produktionens Odoo når inte testmiljöns isolerade nät, så värden frågar
testcontainrarna med docker exec. Bara läsning.
"""
import logging
import subprocess

logger = logging.getLogger(__name__)

DB_CONTAINER = "odoo19-test-db-1"
ODOO_CONTAINER = "odoo19-test-odoo-1"
FILESTORE_ROOT = "/var/lib/odoo/.local/share/Odoo/filestore"
COMMAND_TIMEOUT = 15  # sekunder; Cockpit väntar högst 20

_SIZE_SQL = (
    "SELECT datname, pg_database_size(datname) FROM pg_database "
    "WHERE NOT datistemplate AND datname <> 'postgres'"
)


def _docker_exec(container: str, script: str) -> str:
    result = subprocess.run(
        ["docker", "exec", container, "sh", "-c", script],
        capture_output=True, text=True, timeout=COMMAND_TIMEOUT,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or f"slutkod {result.returncode}")
    return result.stdout


def _database_sizes() -> dict[str, int]:
    output = _docker_exec(
        DB_CONTAINER, f'psql -U "$POSTGRES_USER" -d postgres -AtF "|" -c "{_SIZE_SQL}"'
    )
    sizes = {}
    for line in output.splitlines():
        name, size = line.rsplit("|", 1)
        sizes[name] = int(size)
    return sizes


def _filestore_sizes() -> dict[str, int]:
    output = _docker_exec(
        ODOO_CONTAINER, f"[ ! -d {FILESTORE_ROOT} ] || du -sb {FILESTORE_ROOT}/*"
    )
    sizes = {}
    for line in output.splitlines():
        size, path = line.split("\t", 1)
        sizes[path.rsplit("/", 1)[-1]] = int(size)
    return sizes


def list_test_databases() -> dict:
    try:
        databases = _database_sizes()
    except (OSError, subprocess.TimeoutExpired, RuntimeError, ValueError) as error:
        logger.warning("Testmiljöns databaser kunde inte läsas: %s", error)
        return {"ok": False, "error": f"Testmiljön svarar inte: {error}"}
    try:
        filestores = _filestore_sizes()
    except (OSError, subprocess.TimeoutExpired, RuntimeError, ValueError) as error:
        logger.warning("Testmiljöns filestore kunde inte mätas: %s", error)
        filestores = {}
    return {
        "ok": True,
        "databases": [
            {"name": name, "pg_bytes": size, "filestore_bytes": filestores.get(name, 0)}
            for name, size in sorted(databases.items())
        ],
    }
