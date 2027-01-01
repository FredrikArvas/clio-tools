"""
backup_code.py
Sparar koden och versionerna som hör till nattens databasdumpar. Körs på servern.

Usage:
    python3 backup_code.py --root BACKUPMAPP --date ÅÅÅÅ-MM-DD [--no-images]

Skriver:
    code/<mapp>-<kontrollsumma>.tar.gz   en per monterad mapp, ny bara när innehållet ändrats
    images/<id>.tar.gz                   Odoo-imagen, ny bara när den byggts om
    postgres/<datum>/versions.json       vad som hör ihop med den dagens dumpar

Återställning: se CLAUDE.md i samma mapp.
"""

import argparse
import fnmatch
import gzip
import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

ODOO_CONTAINER = "odoo19-odoo-1"
DB_CONTAINER = "odoo19-db-1"
OTHER_CONTAINERS = ("odoo19-neo4j-family-1",)
DB_USER = "odoo"
SKIPPED_FOLDERS = {".git", "__pycache__", "node_modules", ".venv"}
# Hemligheter hör inte hemma i en kopia som synkas till ett molnkonto.
SECRET_PATTERNS = (".env", ".env.*", "*.key", "*.pem", "*.p12", "*.pfx")
NOT_SECRET = (".env.example",)
COMMAND_TIMEOUT = 600
IMAGE_TIMEOUT = 3600

logger = logging.getLogger("clio-odoo-backup")


class BackupError(Exception):
    """Ett steg misslyckades."""


def run_command(command: list) -> str:
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=COMMAND_TIMEOUT)
    if result.returncode != 0:
        raise BackupError(f"{' '.join(command[:5])}: {result.stderr.strip()[-1000:]}")
    return result.stdout


def is_secret(name: str) -> bool:
    if name in NOT_SECRET:
        return False
    return any(fnmatch.fnmatch(name, pattern) for pattern in SECRET_PATTERNS)


def _git(folder: Path, *arguments: str) -> str:
    # safe.directory: mappen kan ägas av en annan användare än den som kör.
    return run_command(["git", "-c", f"safe.directory={folder}", "-C", str(folder), *arguments])


def is_git_folder(folder: Path) -> bool:
    return any((path / ".git").exists() for path in (folder, *folder.parents))


def list_files(folder: Path) -> list:
    """Relativa sökvägar som ska sparas. I git: allt utom det som .gitignore utesluter."""
    if is_git_folder(folder):
        names = _git(folder, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0")
    else:
        names = []
        for root, folders, files in os.walk(folder):
            links = [name for name in folders if os.path.islink(os.path.join(root, name))]
            folders[:] = [name for name in folders if name not in SKIPPED_FOLDERS]
            names.extend(Path(root, name).relative_to(folder).as_posix() for name in files + links)
    found = []
    for name in sorted(set(filter(None, names))):
        path = folder / name
        # En raderad men ännu inte committad fil står kvar i git-listan.
        if (path.is_file() or path.is_symlink()) and not is_secret(path.name):
            found.append(name)
    return found


def content_hash(folder: Path, names: list) -> str:
    digest = hashlib.sha256()
    for name in names:
        path = folder / name
        if path.is_symlink():
            kind, data = "l", os.readlink(path).encode()
        else:
            kind = "x" if os.access(path, os.X_OK) else "f"
            data = path.read_bytes()
        digest.update(f"{kind} {name}\0{len(data)}\0".encode())
        digest.update(data)
    return digest.hexdigest()[:12]


def archive_folder(folder: Path, label: str, code_root: Path) -> str:
    """Packar mappen om innehållet inte redan är sparat. Returnerar arkivets filnamn."""
    names = list_files(folder)
    archive = code_root / f"{label}-{content_hash(folder, names)}.tar.gz"
    if not archive.exists():
        code_root.mkdir(parents=True, exist_ok=True)
        partial = archive.with_suffix(".tmp")
        with tarfile.open(partial, "w:gz") as tar:
            for name in names:
                tar.add(folder / name, arcname=name, recursive=False)
        partial.replace(archive)
    return archive.name


def mounted_folders() -> list:
    """(källa, plats i containern) för mapparna Odoo faktiskt kör med."""
    mounts = json.loads(run_command(["docker", "inspect", "-f", "{{json .Mounts}}", ODOO_CONTAINER]))
    return sorted(
        (mount["Source"], mount["Destination"]) for mount in mounts
        # Bara kod: /etc/odoo har lösenord och tas redan av konfigbackupen.
        if mount["Type"] == "bind" and mount["Destination"].startswith("/mnt/") and Path(mount["Source"]).is_dir()
    )


def describe_folder(source: str, destination: str, code_root: Path) -> dict:
    folder = Path(source)
    entry = {"source": source, "destination": destination,
             "archive": archive_folder(folder, destination.strip("/").replace("/", "_"), code_root)}
    if is_git_folder(folder):
        entry["commit"] = _git(folder, "rev-parse", "HEAD").strip()
        entry["has_local_changes"] = bool(_git(folder, "status", "--porcelain", "--", ".").strip())
    return entry


def describe_container(name: str) -> dict:
    image_id, tag = run_command(["docker", "inspect", "-f", "{{.Image}} {{.Config.Image}}", name]).split()
    digests = run_command(["docker", "image", "inspect", "-f", "{{json .RepoDigests}}", image_id])
    return {"tag": tag, "id": image_id, "digests": json.loads(digests)}


def save_image(image: dict, images_root: Path) -> str:
    """docker save | gzip, en gång per image."""
    archive = images_root / f"{image['id'].split(':')[-1][:12]}.tar.gz"
    if not archive.exists():
        images_root.mkdir(parents=True, exist_ok=True)
        partial = archive.with_suffix(".tmp")
        with subprocess.Popen(["docker", "save", image["tag"]], stdout=subprocess.PIPE) as save:
            with gzip.open(partial, "wb", compresslevel=1) as target:
                shutil.copyfileobj(save.stdout, target)
            code = save.wait(timeout=IMAGE_TIMEOUT)
        if code:
            partial.unlink()
            raise BackupError(f"docker save {image['tag']} misslyckades ({code})")
        partial.replace(archive)
    return archive.name


def _query(database: str, sql: str) -> list:
    output = run_command(["docker", "exec", DB_CONTAINER, "psql", "-X", "-At", "-v", "ON_ERROR_STOP=1",
                          "-U", DB_USER, "-d", database, "-c", sql])
    return output.splitlines()


def module_versions(database: str) -> dict:
    """Installerade moduler och versioner, eller tomt för en databas som inte är Odoo."""
    if _query(database, "SELECT to_regclass('public.ir_module_module') IS NULL") == ["t"]:
        return {}
    rows = _query(database, "SELECT name, latest_version FROM ir_module_module "
                            "WHERE state = 'installed' ORDER BY name")
    return dict(row.split("|", 1) for row in rows)


def collect(root: Path, with_images: bool) -> tuple:
    """(versionsuppgifterna, felen). Ett fel stoppar inte de övriga delarna."""
    versions, errors = {"folders": [], "containers": {}, "databases": {}}, []

    def attempt(label: str, action) -> None:
        try:
            action()
        except (BackupError, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
            logger.error("%s: %s", label, error)
            errors.append(f"{label}: {error}")

    def add_folder(source: str, destination: str) -> None:
        versions["folders"].append(describe_folder(source, destination, root / "code"))

    def add_container(name: str) -> None:
        image = describe_container(name)
        versions["containers"][name] = image
        if with_images and name == ODOO_CONTAINER:
            image["archive"] = save_image(image, root / "images")

    def add_database(name: str) -> None:
        versions["databases"][name] = module_versions(name)

    def add_all() -> None:
        for source, destination in mounted_folders():
            attempt(source, lambda: add_folder(source, destination))
        for name in (ODOO_CONTAINER, DB_CONTAINER, *OTHER_CONTAINERS):
            attempt(name, lambda: add_container(name))
        for name in _query("postgres", "SELECT datname FROM pg_database "
                                       "WHERE NOT datistemplate AND datname <> 'postgres' ORDER BY 1"):
            attempt(name, lambda: add_database(name))

    attempt("inventering", add_all)
    return versions, errors


def main(argv: list = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="Spara kod och versioner till säkerhetskopian")
    parser.add_argument("--root", required=True, type=Path, help="Backupmappen")
    parser.add_argument("--date", required=True, help="Dagens mapp, ÅÅÅÅ-MM-DD")
    parser.add_argument("--no-images", action="store_true", help="Spara inte Docker-imagen")
    args = parser.parse_args(argv)
    versions, errors = collect(args.root, not args.no_images)
    target = args.root / "postgres" / args.date / "versions.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    versions["errors"] = errors
    target.write_text(json.dumps(versions, indent=1, ensure_ascii=False), encoding="utf-8")
    logger.info("%d mappar och %d databaser beskrivna i %s, %d fel",
                len(versions["folders"]), len(versions["databases"]), target, len(errors))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
