"""
sysmap.py — genererad systemkarta över EliteDesk + avvikelselarm.

Läser av servern (docker, systemd, cron, diskar, modulerna i repot), skriver en SYSTEMKARTA.md med en
Mermaid-bild och tabeller, och jämför mot gårdagens avläsning (state) och mot registry.yaml:

    drift:new        ny container/tjänst/timer sedan förra körningen
    drift:down       container som var uppe men nu är nere eller borta
    drift:failed     clio-/ollama-enhet i läget `failed`
    drift:uncovered  körande container som versionwatch inte bevakar (finns inte i registry.yaml)

Första körningen sparar bara en baslinje (inga "ny"-fynd). Samband i bilden kommer från topology.yaml
(handskrivna, markerade verified: true/false). Allt externt går via injicerbart `run`.
"""

from __future__ import annotations

import os
import re
from datetime import datetime
from pathlib import Path
from typing import Callable

import yaml

from probes import ProbeError, run_command
from versions import Finding

UNIT_GLOBS = ["clio-*", "ollama.service"]
SHOW_PROPS = ("Id,Description,ActiveState,SubState,UnitFileState,NextElapseUSecRealtime,LastTriggerUSec,"
              "TimersCalendar,TimersMonotonic")
BOILERPLATE = ("NCC", "Verksamhets- och", "Kontext för", "Tekniska instruktioner", "inbox/", "Kodord", "Senast",
               "Läs ", "Se ", "Detta dokument")
DEFAULT_OUT = Path.home() / "logs" / "SYSTEMKARTA.md"
DESC_MAX = 110


# ── Parsning ────────────────────────────────────────────────────────────────

def parse_docker(text: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        parts = line.split("|")
        if len(parts) < 7 or not parts[0]:
            continue
        name, image, status, ports, project, service, networks = (p.strip() for p in parts[:7])
        out.append({"name": name, "image": image, "status": status, "ports": ports, "project": project,
                    "service": service, "networks": networks, "up": status.startswith("Up")})
    return out


def parse_show(text: str) -> list[dict]:
    """Utdata från `systemctl show a b c`: block av Key=Value, åtskilda av tomrad."""
    blocks, current = [], {}
    for line in text.splitlines():
        if not line.strip():
            if current:
                blocks.append(current)
                current = {}
            continue
        key, _, value = line.partition("=")
        current[key] = value
    if current:
        blocks.append(current)
    return [b for b in blocks if b.get("Id")]


def parse_cron(text: str) -> tuple[list[dict], list[str]]:
    """Returnerar (aktiva rader, avstängda rader som är markerade med AVSTANGD/AVSTÄNGD)."""
    active, disabled = [], []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("#"):
            if re.search(r"AVST[AÄ]NGD", line, re.IGNORECASE):
                disabled.append(line.lstrip("# ").strip()[:160])
            continue
        parts = line.split(None, 5)
        if len(parts) == 6 and all(re.fullmatch(r"[\d*/,\-]+", p) for p in parts[:5]):
            active.append({"schedule": " ".join(parts[:5]), "command": parts[5], "what": short_command(parts[5])})
    return active, disabled


def short_command(command: str) -> str:
    """'…/clio-agent-job/run.py --profile …/richard.yaml >> log' -> 'clio-agent-job/run.py --profile richard.yaml'."""
    command = command.split(">>")[0].split(" > ")[0].strip()
    if "hc-ping.com" in command:
        return "healthchecks.io-ping"
    tokens = [t for t in command.split() if "=" not in t.split("/")[0] or "/" in t.split("=")[0]]
    shown = []
    for token in tokens:
        if token.startswith("/"):
            parts = token.rstrip("/").split("/")
            if token.endswith((".py", ".sh", ".yaml", ".yml")):
                token = "/".join(parts[-2:]) if token.endswith((".py", ".sh")) else parts[-1]
            else:
                token = parts[-1]
        shown.append(token)
    text = " ".join(shown)
    for prefix in ("sudo ", ".venv/bin/python ", "venv/bin/python3 ", "python3 ", "python "):
        text = text.replace(prefix, "")
    return text[:100]


def _describe(path: Path) -> str:
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            text = line.strip()
            if (text and text[0].isalnum()
                    and not text.startswith(("**", *BOILERPLATE))):          # hoppar över rubriker, listor, ramar, citat
                return re.sub(r"[*`>]", "", text).strip()[:DESC_MAX]
    except OSError:
        pass
    return ""


def scan_modules(root: Path) -> list[dict]:
    mods = []
    for path in sorted(root.glob("clio[-_]*")):
        if not path.is_dir() or path.name.startswith("."):
            continue
        claude, readme = path / "CLAUDE.md", path / "README.md"
        mods.append({"name": path.name, "claude": claude.exists(), "readme": readme.exists(),
                     "tests": (path / "tests").is_dir(),
                     "desc": _describe(claude) if claude.exists() else (_describe(readme) if readme.exists() else "")})
    return mods


# ── Avläsning ───────────────────────────────────────────────────────────────

def collect_inventory(root: Path, run: Callable = run_command) -> dict:
    inv: dict = {"containers": [], "units": [], "cron": [], "cron_disabled": [], "disks": [], "errors": []}

    def attempt(label: str, fn):
        try:
            return fn()
        except ProbeError as exc:
            inv["errors"].append(f"{label}: {str(exc)[:120]}")
            return ""

    fmt = ('{{.Names}}|{{.Image}}|{{.Status}}|{{.Ports}}|{{.Label "com.docker.compose.project"}}|'
           '{{.Label "com.docker.compose.service"}}|{{.Networks}}')
    inv["containers"] = parse_docker(attempt("docker", lambda: run(["docker", "ps", "-a", "--format", fmt])))

    names_text = attempt("systemctl", lambda: run(["systemctl", "list-unit-files", *UNIT_GLOBS,
                                                   "--no-pager", "--plain", "--no-legend"]))
    names = sorted({line.split()[0] for line in names_text.splitlines() if line.split()})
    if names:
        show = attempt("systemctl show", lambda: run(["systemctl", "show", *names, f"--property={SHOW_PROPS}"]))
        inv["units"] = parse_show(show)

    inv["cron"], inv["cron_disabled"] = parse_cron(attempt("crontab", lambda: run(["crontab", "-l"])))

    df = attempt("df", lambda: run(["df", "-h", "--output=target,size,used,pcent", "/", *_mounts()]))
    seen: set[str] = set()
    for line in df.splitlines()[1:]:
        cols = line.split()
        if len(cols) == 4 and cols[0] not in seen:
            seen.add(cols[0])
            inv["disks"].append(cols)
    inv["modules"] = scan_modules(root)
    return inv


def _mounts() -> list[str]:
    base = Path("/mnt")
    return sorted(str(p) for p in base.iterdir() if p.is_dir()) if base.is_dir() else []


# ── Snapshot och avvikelser ─────────────────────────────────────────────────

def snapshot(inv: dict) -> dict:
    return {"containers": {c["name"]: "up" if c["up"] else "down" for c in inv["containers"]},
            "units": {u["Id"]: u.get("ActiveState", "") for u in inv["units"]}}


def covered_containers(registry: dict) -> set[str]:
    covered: set[str] = set()
    for svc in registry.get("services", []):
        if svc.get("probe", {}).get("container"):
            covered.add(svc["probe"]["container"])
        covered.update(svc.get("containers") or [])
    return covered


def find_drift(inv: dict, registry: dict, previous: dict | None) -> list[Finding]:
    findings: list[Finding] = []
    current = snapshot(inv)
    by_name = {c["name"]: c for c in inv["containers"]}
    ignore = set((registry.get("systemkarta") or {}).get("ignore") or [])

    for unit in inv["units"]:
        if unit.get("ActiveState") == "failed":
            findings.append(Finding(
                "drift", unit["Id"], f"drift:failed:{unit['Id']}",
                f"{unit['Id']} har status failed ({unit.get('Description', '')[:70]})",
                remind_days=3, rank=0))

    covered = covered_containers(registry) | ignore
    for container in inv["containers"]:
        if container["up"] and container["name"] not in covered:
            findings.append(Finding(
                "drift", container["name"], f"drift:uncovered:{container['name']}",
                f"Container som versionwatch inte bevakar: {container['name']} ({container['image']})",
                remind_days=30, rank=2))

    if previous is not None:
        for name, state in current["containers"].items():
            if name not in previous.get("containers", {}) and state == "up" and name not in ignore:
                findings.append(Finding("drift", name, f"drift:new:{name}",
                                        f"Ny container: {name} ({by_name[name]['image']})", remind_days=30, rank=2))
        for name, state in previous.get("containers", {}).items():
            if state == "up" and current["containers"].get(name) != "up" and name not in ignore:
                where = "borta" if name not in current["containers"] else "nere"
                findings.append(Finding("drift", name, f"drift:down:{name}:{datetime.now():%Y-%m-%d}",
                                        f"Container som var uppe är nu {where}: {name}", remind_days=7, rank=1))
        for unit in inv["units"]:
            if unit["Id"] not in previous.get("units", {}):
                findings.append(Finding("drift", unit["Id"], f"drift:new:{unit['Id']}",
                                        f"Ny systemd-enhet: {unit['Id']} ({unit.get('Description', '')[:70]})",
                                        remind_days=30, rank=2))
    return findings


# ── Rendering ───────────────────────────────────────────────────────────────

def _node_id(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "_", name)


def _tag(image: str) -> str:
    return image.rsplit(":", 1)[1] if ":" in image.rsplit("/", 1)[-1] else image.rsplit("/", 1)[-1][:14]


def _calendar(unit: dict) -> str:
    match = re.search(r"OnCalendar=([^;}]+)", unit.get("TimersCalendar", ""))
    return match.group(1).strip() if match else ""


def _schedule(unit: dict) -> str:
    """Läsbart schema: 'var 10 min', '*-*-* 06:45:00', 'OnUnitActiveSec=5min' eller '–'."""
    calendar = _calendar(unit)
    if calendar:
        match = re.fullmatch(r"(?:\w{3} )?\*-\*-\* \*:([\d,]+)(?::00)?", calendar)
        if match:
            minutes = [int(m) for m in match.group(1).split(",")]
            if len(minutes) > 1 and len({b - a for a, b in zip(minutes, minutes[1:])}) == 1:
                return f"var {minutes[1] - minutes[0]} min"
        return calendar
    monotonic = re.search(r"(On\w+Sec)=([^;}]+)", unit.get("TimersMonotonic", ""))
    return f"{monotonic.group(1)}={monotonic.group(2).strip()}" if monotonic else "–"


def _next(unit: dict) -> str:
    return unit.get("NextElapseUSecRealtime", "") or "–"


def _short_time(text: str) -> str:
    match = re.search(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2})", text or "")
    return match.group(1) if match else (text or "–")


def build_diagram(inv: dict, topology: dict) -> str:
    lines = ["flowchart LR"]
    nodes: set[str] = set()
    projects: dict[str, list[dict]] = {}
    for container in inv["containers"]:
        if container["up"]:
            projects.setdefault(container["project"] or "(utan compose)", []).append(container)

    lines.append('  subgraph docker["Docker på EliteDesk"]')
    for project, containers in sorted(projects.items()):
        lines.append(f'    subgraph p_{_node_id(project)}["{project}"]')
        for c in containers:
            lines.append(f'      {_node_id(c["name"])}["{c["name"]}<br/>{_tag(c["image"])}"]')
            nodes.add(c["name"])
        lines.append("    end")
    lines.append("  end")

    timers = [u for u in inv["units"] if u["Id"].endswith(".timer") and u.get("ActiveState") == "active"]
    services = {u["Id"]: u for u in inv["units"] if u["Id"].endswith(".service")}
    shown = [u for u in services.values() if u.get("ActiveState") in ("active", "failed")]
    triggered = {t["Id"][:-6] + ".service" for t in timers}
    lines.append('  subgraph systemd["Egna tjänster och timers (systemd)"]')
    for unit in shown:
        lines.append(f'    {_node_id(unit["Id"])}["{unit["Id"][:-8]}<br/>{unit.get("SubState", "")}"]')
        nodes.add(unit["Id"])
    for name in sorted(triggered):
        if name in services and name not in nodes:       # tjänster som bara körs av sin timer
            lines.append(f'    {_node_id(name)}["{name[:-8]}"]')
            nodes.add(name)
    for timer in timers:
        lines.append(f'    {_node_id(timer["Id"])}(("⏱ {_schedule(timer)[:34]}"))')
        nodes.add(timer["Id"])
    lines.append("  end")

    for name, label in (topology.get("external") or {}).items():
        lines.append(f'  ext_{_node_id(name)}{{{{"{label}"}}}}')
        nodes.add(name)

    for timer in timers:
        target = timer["Id"][:-6] + ".service"
        if target in nodes:
            lines.append(f"  {_node_id(timer['Id'])} --> {_node_id(target)}")

    def ref(name: str) -> str:
        return f"ext_{_node_id(name)}" if name in (topology.get("external") or {}) else _node_id(name)

    for edge in topology.get("edges") or []:
        if edge["from"] in nodes and edge["to"] in nodes:
            arrow = "-->" if edge.get("verified", True) else "-.->"
            label = f'|{edge["label"]}|' if edge.get("label") else ""
            lines.append(f"  {ref(edge['from'])} {arrow}{label} {ref(edge['to'])}")

    failed = [u["Id"] for u in inv["units"] if u.get("ActiveState") == "failed" and u["Id"] in nodes]
    if failed:
        lines.append("  classDef failed stroke:#c00,stroke-width:3px")
        lines.append("  class " + ",".join(_node_id(n) for n in failed) + " failed")
    return "\n".join(lines)


def _table(headers: list[str], rows: list[list[str]]) -> list[str]:
    if not rows:
        return ["_Inga._"]
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    out += ["| " + " | ".join(str(c).replace("|", "/") for c in row) + " |" for row in rows]
    return out


def render(inv: dict, registry: dict, topology: dict, findings: list[Finding],
           generated: datetime, commit: str = "") -> str:
    covered = covered_containers(registry)
    ctx = {}
    for svc in registry.get("services", []):
        for name in ([svc.get("probe", {}).get("container")] + list(svc.get("containers") or [])):
            if name:
                ctx[name] = svc.get("context", "")
    up = [c for c in inv["containers"] if c["up"]]
    down = [c for c in inv["containers"] if not c["up"]]
    timers = [u for u in inv["units"] if u["Id"].endswith(".timer")]
    services = [u for u in inv["units"] if not u["Id"].endswith(".timer")]

    md = ["# Systemkarta — EliteDesk", "",
          f"_Genererad {generated:%Y-%m-%d %H:%M} av clio-versionwatch{f' (repo {commit})' if commit else ''}. "
          "Ändra inte för hand — kör `python vwatch.py --systemkarta`. Samband i bilden är handskrivna i `topology.yaml`; "
          "streckade pilar är ej verifierade._", ""]
    if findings:
        md += ["## Avvikelser just nu", *[f"- {f.title}" for f in sorted(findings, key=lambda f: f.rank)], ""]
    if inv["errors"]:
        md += ["## Avläsningsfel", *[f"- {e}" for e in inv["errors"]], ""]

    md += ["## Bild", "", "```mermaid", build_diagram(inv, topology), "```", ""]

    md += ["## Containrar som körs", ""]
    md += _table(["Container", "Image", "Port", "Status", "Bevakas", "Används till"],
                 [[c["name"], c["image"], c["ports"].replace(", ", "<br>")[:80], c["status"],
                   "ja" if c["name"] in covered else "**nej**", ctx.get(c["name"], "")] for c in up])
    md += ["", "## Stoppade containrar (kandidater för städning)", ""]
    md += _table(["Container", "Image", "Status"], [[c["name"], c["image"], c["status"]] for c in down])

    md += ["", "## Egna tjänster (systemd)", ""]
    md += _table(["Enhet", "Beskrivning", "Status", "Autostart"],
                 [[u["Id"], u.get("Description", "")[:90],
                   f'{u.get("ActiveState", "")}/{u.get("SubState", "")}' + (" ⚠" if u.get("ActiveState") == "failed" else ""),
                   u.get("UnitFileState", "")] for u in services])
    md += ["", "## Timers", ""]
    md += _table(["Timer", "Schema", "Nästa", "Senaste", "Status"],
                 [[t["Id"], _schedule(t), _short_time(_next(t)), _short_time(t.get("LastTriggerUSec", "")),
                   f'{t.get("ActiveState", "")}/{t.get("UnitFileState", "")}'] for t in timers])

    md += ["", "## Cron (clioadmin)", ""]
    md += _table(["Schema", "Vad"], [[f"`{c['schedule']}`", c["what"]] for c in inv["cron"]])
    if inv["cron_disabled"]:
        md += ["", "Avstängda rader: " + "; ".join(inv["cron_disabled"])]

    md += ["", "## Diskar", ""]
    md += _table(["Monterad på", "Storlek", "Använt", "%"], inv["disks"])

    mods = inv.get("modules", [])
    md += ["", f"## Moduler i repot ({len(mods)})", ""]
    md += _table(["Modul", "CLAUDE.md", "README", "Tester", "Beskrivning"],
                 [[m["name"], "✔" if m["claude"] else "–", "✔" if m["readme"] else "–",
                   "✔" if m["tests"] else "–", m["desc"]] for m in mods])
    return "\n".join(md) + "\n"


# ── Ingång ──────────────────────────────────────────────────────────────────

def load_topology(registry: dict, base: Path) -> dict:
    path = base / (registry.get("systemkarta") or {}).get("topology", "topology.yaml")
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except OSError:
        return {}


def output_path(registry: dict) -> Path:
    configured = os.environ.get("VWATCH_MAP_OUT") or (registry.get("systemkarta") or {}).get("out")
    return Path(os.path.expanduser(configured)) if configured else DEFAULT_OUT


def git_commit(root: Path, run: Callable = run_command) -> str:
    try:
        return run(["git", "-C", str(root), "rev-parse", "--short", "HEAD"]).strip()
    except ProbeError:
        return ""


def check_all(registry: dict, today, state: dict | None = None, run: Callable = run_command,
              root: Path | None = None, now: datetime | None = None,
              write: bool = True) -> tuple[list[Finding], str]:
    """Läser av servern, skriver kartan, returnerar (avvikelser, översiktsrad). Av om `systemkarta` saknas i registret."""
    if "systemkarta" not in registry:
        return [], ""
    base = Path(__file__).resolve().parent
    root = root or Path(os.environ.get("VWATCH_REPO_ROOT") or base.parent)
    inv = collect_inventory(root, run)
    previous = (state or {}).get("inventory")
    findings = find_drift(inv, registry, previous)
    if state is not None:
        state["inventory"] = snapshot(inv)
        state["inventory_errors"] = inv["errors"]
    if write:
        out = output_path(registry)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(render(inv, registry, load_topology(registry, base), findings,
                              now or datetime.now(), git_commit(root, run)), encoding="utf-8")
    failed = sum(1 for u in inv["units"] if u.get("ActiveState") == "failed")
    summary = (f"{sum(c['up'] for c in inv['containers'])} containrar uppe, "
               f"{sum(u['Id'].endswith('.timer') for u in inv['units'])} timers, {failed} enheter failed")
    return findings, summary
