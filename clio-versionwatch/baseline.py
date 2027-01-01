"""
baseline.py — larm när servern avviker från baslinjen (BASLINJE_ELITEDESK.md).

Baslinjen säger vad som SKA finnas. Regler:
    prod saknas eller är nere           🔴
    finns på servern men inte i filen   🟡
    backup för gammal eller saknas      🔴
    disk över gränsen, failed enhet     🟡
Klasserna test, avveckla och ? larmar inte för att de saknas eller är nere.

Går något inte att läsa av blir det ett `baslinje:fel:`-fynd, och då stängs inga punkter på göralistan.
Allt externt går via injicerbara `run` och `fetch`.
"""

from __future__ import annotations

import json
import os
import urllib.request
from datetime import datetime
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Callable

import sysmap
from probes import ProbeError, run_command
from versions import Finding

UNIT_DIR = Path("/etc/systemd/system")
SECTIONS = ("Containrar", "Tjänster", "Cron", "Odoo-databaser", "Qdrant-samlingar")
HIGH, MEDIUM = 0, 2


def _finding(rule: str, name: str, title: str, rank: int) -> Finding:
    return Finding("baslinje", name, f"baslinje:{rule}:{name}", title,
                   remind_days=1 if rank == HIGH else 7, rank=rank)


# ── Baslinjefilen ───────────────────────────────────────────────────────────

def parse(text: str) -> dict[str, list[tuple[str, str]]]:
    """Ger {rubrik: [(namnmönster, klass)]} för tabellerna med kolumnerna Namn och Klass."""
    result: dict[str, list[tuple[str, str]]] = {}
    section, header = "", None
    for line in text.splitlines():
        if line.startswith("## "):
            section, header = next((s for s in SECTIONS if line[3:].startswith(s)), ""), None
            if line[3:].startswith("Odoo 18"):
                section = ""
            continue
        if not section or not line.startswith("|"):
            continue
        cells = [c.strip().replace("\\*", "*") for c in line.strip().strip("|").split("|")]
        if header is None:
            header = cells
            continue
        if set(line) <= set("|-: "):
            continue
        row = dict(zip(header, cells))
        for name in row.get("Namn", "").split(","):
            if name.strip():
                result.setdefault(section, []).append((name.strip(), row.get("Klass", "?")))
    return result


def _is_listed(name: str, entries: list[tuple[str, str]]) -> bool:
    return any(fnmatchcase(name, pattern) for pattern, _ in entries)


def _required(entries: list[tuple[str, str]]) -> list[str]:
    return [pattern for pattern, klass in entries if klass == "prod"]


def compare(label: str, rule: str, entries: list[tuple[str, str]],
            present: dict[str, bool]) -> list[Finding]:
    """`present` är namn -> uppe. Ger fynd för prod som saknas/är nere och för det olistade."""
    findings = []
    for pattern in _required(entries):
        matches = [up for name, up in present.items() if fnmatchcase(name, pattern)]
        if not matches:
            findings.append(_finding(f"{rule}-saknas", pattern, f"{label} saknas: {pattern}", HIGH))
        elif not all(matches):
            findings.append(_finding(f"{rule}-nere", pattern, f"{label} är nere: {pattern}", HIGH))
    for name in sorted(present):
        if not _is_listed(name, entries):
            findings.append(_finding(f"{rule}-okand", name, f"{label} finns inte i baslinjen: {name}", MEDIUM))
    return findings


# ── Systemd och cron ────────────────────────────────────────────────────────

def own_units(unit_dir: Path = UNIT_DIR) -> set[str]:
    """Tjänster vi själva lagt dit: vanliga filer i /etc/systemd/system (länkar är paketens)."""
    if not unit_dir.is_dir():
        return set()
    return {p.stem for p in unit_dir.glob("*.service")
            if not p.is_symlink() and not p.name.startswith("snap.")}


def check_units(entries: list[tuple[str, str]], run: Callable, unit_dir: Path) -> list[Finding]:
    names = sorted({pattern for pattern, _ in entries if "*" not in pattern})
    units = [f"{n}.{kind}" for n in names for kind in ("service", "timer", "path")]
    shown = run(["systemctl", "show", *units, "--property=Id,LoadState,ActiveState"]) if units else ""
    state = {b["Id"]: b for b in sysmap.parse_show(shown)}

    def loaded(unit: str) -> bool:
        return state.get(unit, {}).get("LoadState") == "loaded"

    findings = []
    for name in _required(entries):
        # Startas tjänsten av en timer eller path är den vilande däremellan: då ska den enheten vara aktiv.
        unit = next((u for u in (f"{name}.timer", f"{name}.path") if loaded(u)), f"{name}.service")
        if not loaded(unit):
            findings.append(_finding("tjanst-saknas", name, f"Tjänst saknas: {name}", HIGH))
        elif state[unit].get("ActiveState") not in ("active", "activating", "reloading"):
            findings.append(_finding("tjanst-nere", name, f"Tjänst är nere: {unit}", HIGH))
    for name in sorted(own_units(unit_dir)):
        if not _is_listed(name, entries):
            findings.append(_finding("tjanst-okand", name, f"Tjänst finns inte i baslinjen: {name}", MEDIUM))
    return findings


def check_failed(run: Callable) -> list[Finding]:
    """Failed enheter utanför UNIT_GLOBS; de övriga rapporteras redan av systemkartan."""
    listed = run(["systemctl", "list-units", "--state=failed", "--plain", "--no-legend", "--no-pager"])
    names = [line.split()[0] for line in listed.splitlines() if line.split()]
    return [_finding("failed", name, f"Enhet har status failed: {name}", MEDIUM) for name in names
            if not any(fnmatchcase(name, glob) for glob in sysmap.UNIT_GLOBS)]


def check_cron(entries: list[tuple[str, str]], cron: list[dict]) -> list[Finding]:
    def matches(pattern: str, job: dict) -> bool:
        return pattern in job["command"] or pattern in job["what"]

    findings = [_finding("cron-saknas", p, f"Cronjobb saknas: {p}", HIGH)
                for p in _required(entries) if not any(matches(p, job) for job in cron)]
    for job in cron:
        if not any(matches(pattern, job) for pattern, _ in entries):
            findings.append(_finding("cron-okand", job["what"],
                                     f"Cronjobb finns inte i baslinjen: {job['what']}", MEDIUM))
    return findings


# ── Databaser, Qdrant, backup, diskar ───────────────────────────────────────

def read_databases(container: str, run: Callable) -> list[str]:
    out = run(["docker", "exec", container, "psql", "-U", "odoo", "-d", "postgres", "-tAc",
               "SELECT datname FROM pg_database WHERE NOT datistemplate AND datname <> 'postgres'"])
    return [line.strip() for line in out.splitlines() if line.strip()]


def fetch_collections(url: str) -> list[str]:
    with urllib.request.urlopen(url, timeout=10) as response:
        return [c["name"] for c in json.load(response)["result"]["collections"]]


def _age_hours(root: Path, pattern: str, now: datetime) -> float | None:
    times = [p.stat().st_mtime for p in root.glob(pattern) if p.stat().st_size > 0]
    return (now.timestamp() - max(times)) / 3600 if times else None


def check_backups(root: Path, databases: list[str], max_hours: float, now: datetime,
                  neo4j_containers: list[str]) -> list[Finding]:
    wanted = [(db, f"databasen {db}", f"postgres/*/{db}.sql.gz") for db in databases]
    wanted += [("konfiguration", "serverns konfiguration", "server/elitedeskgpu-config-*.tar.gz"),
               *((name, f"Neo4j-grafen {name}", f"neo4j/*/{name}.dump") for name in neo4j_containers)]
    findings = []
    for name, label, pattern in wanted:
        age = _age_hours(root, pattern, now)
        if age is None:
            findings.append(_finding("backup", name, f"Backup saknas för {label}", HIGH))
        elif age > max_hours:
            findings.append(_finding("backup", name, f"Backup av {label} är {age / 24:.1f} dygn gammal", HIGH))
    return findings


def check_backup_log(log_file: Path) -> list[Finding]:
    """Nattskriptet kan skriva dumparna och ändå fallera på något annat, t.ex. filestore."""
    lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
    last = next((line for line in reversed(lines) if "=== Backup klar" in line), "")
    if "MISSLYCKADES" not in last:
        return []
    return [_finding("backup", "nattkorningen", f"Nattens backup rapporterade fel: {last}", HIGH)]


def check_disks(disks: list[list[str]], max_percent: int) -> list[Finding]:
    findings = []
    for mount, _size, _used, percent in disks:
        if int(percent.rstrip("%") or 0) >= max_percent:
            findings.append(_finding("disk", mount, f"Disken {mount} är full till {percent}", MEDIUM))
    return findings


# ── Ingång ──────────────────────────────────────────────────────────────────

def check_all(registry: dict, today=None, run: Callable = run_command,
              fetch: Callable = fetch_collections, now: datetime | None = None,
              unit_dir: Path = UNIT_DIR) -> tuple[list[Finding], str]:
    """Returnerar (avvikelser, översiktsrad). Av om `baslinje` saknas i registret."""
    config = registry.get("baslinje")
    if not config:
        return [], ""
    now = now or datetime.now()
    path = Path(os.environ.get("VWATCH_BASELINE") or config["file"])
    try:
        base = parse(path.read_text(encoding="utf-8"))
    except OSError as exc:
        return [_finding("fel", "fil", f"Baslinjen gick inte att läsa: {exc}", HIGH)], "FEL: baslinjen oläsbar"
    missing = [s for s in SECTIONS if not base.get(s)]
    if missing:
        text = f"Baslinjen saknar tabell för: {', '.join(missing)}"
        return [_finding("fel", "fil", text, HIGH)], "FEL: baslinjen ofullständig"

    findings: list[Finding] = []

    def attempt(label: str, check: Callable[[], list[Finding]]) -> None:
        try:
            findings.extend(check())
        except (ProbeError, OSError, ValueError, KeyError) as exc:
            findings.append(_finding("fel", label, f"Baslinjen: {label} gick inte att läsa ({exc})", HIGH))

    inventory = sysmap.collect_inventory(Path(__file__).resolve().parent.parent, run)
    for error in inventory["errors"]:
        findings.append(_finding("fel", error.split(":")[0], f"Baslinjen: avläsningen misslyckades ({error})", HIGH))
    read_ok = {label.split(":")[0] for label in inventory["errors"]}

    if "docker" not in read_ok:
        containers = {c["name"]: c["up"] for c in inventory["containers"]}
        findings.extend(compare("Container", "container", base["Containrar"],
                                {n: up for n, up in containers.items()
                                 if up or _is_listed(n, base["Containrar"])}))
    if "crontab" not in read_ok:
        findings.extend(check_cron(base["Cron"], inventory["cron"]))
    findings.extend(check_disks(inventory["disks"], config.get("disk_max_percent", 85)))

    attempt("systemd", lambda: check_units(base["Tjänster"], run, unit_dir) + check_failed(run))
    attempt("Qdrant", lambda: compare("Qdrant-samling", "qdrant", base["Qdrant-samlingar"],
                                      {name: True for name in fetch(config["qdrant_url"])}))

    def databases() -> list[Finding]:
        entries = base["Odoo-databaser"]
        present = read_databases(config["db_container"], run)
        found = compare("Databas", "databas", entries, {name: True for name in present})
        prod = [name for name in present if name in _required(entries)]
        return found + check_backups(Path(config["backup_root"]), prod,
                                     config.get("backup_max_hours", 26), now,
                                     config.get("neo4j_containers", []))

    attempt("databaser", databases)
    attempt("backup.log", lambda: check_backup_log(Path(config["backup_root"]) / "backup.log"))

    high = sum(f.rank == HIGH for f in findings)
    summary = f"{len(findings)} avvikelser, varav {high} larm" if findings else "inga avvikelser"
    return findings, summary
