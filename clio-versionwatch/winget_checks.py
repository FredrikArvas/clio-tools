"""
winget_checks.py — programuppdateringar på Windows-datorer, ur deras egna winget-rapporter.

    winget         program att uppdatera på en dator
    winget_stale   datorn har slutat rapportera (tystnad får inte se ut som "allt är uppdaterat")

Datorerna skickar rå utskrift från `winget upgrade` (client/winget-report.ps1), winget_receive.py
sparar den som data/winget/<dator>.json och tolkningen görs här. Ingenting uppgraderas automatiskt.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import date, datetime
from pathlib import Path

from versions import Finding

log = logging.getLogger(__name__)

DATA_DIR = Path(__file__).resolve().parent / "data" / "winget"
STALE_DAYS = 7
SHOW_PACKAGES = 60
ROW_PREFIX = "Dator "
_RULE = re.compile(r"^-{20,}$")
_COLUMNS = 5   # namn, id, version, tillgänglig, källa (rubrikerna följer Windows språk)
# Id:t kommer från datorn och hamnar i ett kommando som klistras in: bara ofarliga tecken godtas.
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")


def _visible(line: str) -> str:
    """Tar bort CR-radslut och förloppsindikatorn som winget skriver över på samma rad."""
    return line.rstrip("\r\n ").split("\r")[-1].lstrip("\ufeff")


def parse_upgrades(output: str) -> list[dict]:
    """Tolkar tabellerna i `winget upgrade`. ValueError om en tabell finns men inte går att läsa."""
    lines = [_visible(line) for line in output.split("\n")]
    packages: list[dict] = []
    for index, line in enumerate(lines):
        if index == 0 or not _RULE.match(line):
            continue
        starts = [m.start() for m in re.finditer(r"\S+", lines[index - 1])]
        if len(starts) != _COLUMNS:
            raise ValueError("okänd tabellrubrik från winget")
        rows = list(_rows(lines[index + 1:], starts))
        if not rows:
            raise ValueError("wingets tabell saknar läsbara rader")
        packages.extend(rows)
    return packages


def _rows(lines: list[str], starts: list[int]):
    """Raderna i en tabell; slutar vid första raden som inte följer kolumnerna."""
    for line in lines:
        cells = [line[a:b].strip() for a, b in zip(starts, starts[1:] + [None])]
        name, package_id, version, available = cells[:4]
        in_columns = all(len(line) > s and line[s - 1] == " " for s in starts[1:4])
        if not (in_columns and name and package_id and available) or " " in package_id:
            return
        yield {"name": name, "id": package_id, "version": version, "available": available}


def is_fix(package: dict) -> bool:
    """Ren rättning: de två första versionsleden är oförändrade. Oklara versioner räknas inte som rättning."""
    old, new = (re.search(r"(\d+)\.(\d+)", package.get(key, "")) for key in ("version", "available"))
    return bool(old and new) and old.groups() == new.groups()


def _line(package: dict) -> str:
    """Kommandot först så att hela raden kan klistras in i PowerShell; resten är en kommentar."""
    info = f"{package['name']}: {package['version']} → {package['available']}"
    if not _SAFE_ID.match(package["id"]):
        return f"# {info}"
    return f"winget upgrade --id {package['id']} --exact   # {info}"


def load_reports(data_dir: Path = DATA_DIR) -> list[dict]:
    reports = []
    for path in sorted(data_dir.glob("*.json")):
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
            report["received"] = datetime.fromisoformat(report["received"])
            report["host"], report["packages"] = str(report["host"]), list(report["packages"])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.warning("Oläsbar winget-rapport %s: %s", path.name, exc)
            continue
        reports.append(report)
    return reports


def _updates(host: str, packages: list[dict], fixes: int) -> Finding:
    ids = sorted(f"{p['id']}={p['available']}" for p in packages)
    digest = hashlib.sha1(",".join(ids).encode()).hexdigest()[:8]
    lines = [_line(p) for p in packages[:SHOW_PACKAGES]]
    if len(packages) > SHOW_PACKAGES:
        lines.append(f"(+{len(packages) - SHOW_PACKAGES} till)")
    if fixes:
        lines.append(f"# {fixes} rena rättningar visas inte; allt på en gång: winget upgrade --all")
    return Finding("winget", host, f"winget:{host}:{digest}",
                   f"Dator {host}: {len(packages)} program att uppdatera",
                   detail="\n".join(lines))


def check(today: date, data_dir: Path = DATA_DIR) -> tuple[list[Finding], list[str]]:
    """Fynd och översiktsrader för alla datorer som någon gång rapporterat."""
    findings: list[Finding] = []
    overview: list[str] = []
    for report in load_reports(data_dir):
        host, received = report["host"], report["received"].date()
        row = f"  {ROW_PREFIX + host:<26}{'winget':<16}"
        if (today - received).days > STALE_DAYS:
            findings.append(Finding(
                "winget_stale", host, f"winget_stale:{host}:{received.isoformat()}",
                f"Dator {host}: ingen winget-rapport sedan {received.isoformat()}"))
            overview.append(f"{row}tyst sedan {received.isoformat()}")
            continue
        shown = [package for package in report["packages"] if not is_fix(package)]
        fixes = len(report["packages"]) - len(shown)
        if shown:
            findings.append(_updates(host, shown, fixes))
        overview.append(f"{row}{len(shown)} att uppdatera, {fixes} rättningar (rapport {received.isoformat()})")
    return findings, overview


def fresh_hosts(overview: list[str]) -> set[str]:
    """Datorer vars rapport var färsk i körningen: bara då får deras punkter stängas."""
    pattern = re.compile(rf"^\s*{ROW_PREFIX}(\S+)\s+winget\s.*\(rapport ")
    return {m.group(1) for m in map(pattern.match, overview) if m}
