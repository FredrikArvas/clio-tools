"""
prune_backups.py
Gallrar säkerhetskopior: de 7 senaste dagarna, en per vecka i 5 veckor, en per månad i 12.

Usage:
    python3 prune_backups.py --root BACKUPMAPP [--run]

Default: torrkörning. Räknar på mapparnas namn, inte ändringstid, och på antalet kopior
som finns: slutar backupen att gå så gallras de gamla inte bort med tiden.
"""

import argparse
import json
import logging
import shutil
import sys
import time
from datetime import date
from pathlib import Path

DATED_FOLDERS = ("postgres", "config", "qdrant", "neo4j")
KEEP_DAILY = 7
KEEP_WEEKLY = 5
KEEP_MONTHLY = 12
# Skyddar ett arkiv som just skrivits men ännu inte står i någon versions.json.
MINIMUM_ARTIFACT_AGE = 2 * 86400

logger = logging.getLogger("clio-odoo-backup")


def dated_folders(parent: Path) -> dict:
    """{datum: mapp}. Mappar med andra namn rörs aldrig."""
    found = {}
    if parent.is_dir():
        for folder in parent.iterdir():
            try:
                day = date.fromisoformat(folder.name)
            except ValueError:
                continue
            if folder.is_dir() and not folder.is_symlink() and day.isoformat() == folder.name:
                found[day] = folder
    return found


def dates_to_keep(dates: list) -> set:
    newest_first = sorted(dates, reverse=True)
    keep = set(newest_first[:KEEP_DAILY])
    for period, count in ((lambda day: day.isocalendar()[:2], KEEP_WEEKLY),
                          (lambda day: (day.year, day.month), KEEP_MONTHLY)):
        newest_in_period = {}
        for day in newest_first:
            newest_in_period.setdefault(period(day), day)
        keep.update(list(newest_in_period.values())[:count])
    return keep


def expired_folders(root: Path) -> list:
    expired = []
    for name in DATED_FOLDERS:
        folders = dated_folders(root / name)
        keep = dates_to_keep(list(folders))
        expired.extend(folder for day, folder in sorted(folders.items()) if day not in keep)
    return expired


def referenced_artifacts(root: Path, removed: list) -> set:
    """Arkiv som kvarvarande versions.json pekar på. None om det inte går att veta."""
    manifests = [folder / "versions.json" for folder in dated_folders(root / "postgres").values()
                 if folder not in removed]
    manifests = [path for path in manifests if path.is_file()]
    if not manifests:
        return None
    used = set()
    for path in manifests:
        try:
            versions = json.loads(path.read_text(encoding="utf-8"))
            used.update(f"code/{entry['archive']}" for entry in versions["folders"])
            used.update(f"images/{entry['archive']}" for entry in versions["containers"].values()
                        if "archive" in entry)
        except (OSError, ValueError, KeyError) as error:
            logger.error("%s kan inte läsas (%s), inga arkiv gallras", path, error)
            return None
    return used


def unused_artifacts(root: Path, removed: list, now: float) -> list:
    used = referenced_artifacts(root, removed)
    if used is None:
        return []
    return [path for kind in ("code", "images") for path in sorted((root / kind).glob("*.tar.gz"))
            if f"{kind}/{path.name}" not in used and now - path.stat().st_mtime > MINIMUM_ARTIFACT_AGE]


def prune(root: Path, is_run: bool) -> list:
    folders = expired_folders(root)
    artifacts = unused_artifacts(root, folders, time.time())
    for path in folders + artifacts:
        logger.info("%s %s", "raderar" if is_run else "skulle radera", path)
    if is_run:
        for folder in folders:
            shutil.rmtree(folder)
        for artifact in artifacts:
            artifact.unlink()
    return folders + artifacts


def main(argv: list = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="Gallra säkerhetskopior")
    parser.add_argument("--root", required=True, type=Path, help="Backupmappen")
    parser.add_argument("--run", action="store_true", help="Radera (default: torrkörning)")
    args = parser.parse_args(argv)
    if not args.root.is_dir():
        logger.error("backupmappen %s finns inte", args.root)
        return 1
    try:
        removed = prune(args.root, args.run)
    except OSError as error:
        logger.error("%s", error)
        return 1
    print(f"{len(removed)} poster {'raderade' if args.run else 'skulle raderas (torrkörning)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
