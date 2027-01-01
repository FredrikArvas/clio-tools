"""
ledger.py — den ackumulerande göralistan (data/goralista.json).

Varje fynd blir en punkt som ligger kvar tills kontrollen som hittade den har LYCKATS utan att se den.
Ett nätfel eller en överhoppad kontroll stänger alltså aldrig något.

Status: open (kräver åtgärd) | watching (bevakas, ingen åtgärd planerad) | resolved.
Filen ligger utanför git och speglas till Odoo (modulen clio_versionwatch). Inga hemligheter skrivs hit.
"""

from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta
from pathlib import Path

import report
import winget_checks
from assess import Assessment
from versions import Finding

DEFAULT_PATH = Path(__file__).resolve().parent / "data" / "goralista.json"
SCHEMA = 1
MAX_RUNS = 730
RECENT_DAYS = 7

# Nyheter att känna till, men inget vi planerar att göra nu.
WATCH_KINDS = ("major", "next_branch", "pip")

ACTIONS = {
    "update": "Uppgradera enligt rutinen i GORALISTA.md.",
    "os_apt": "apt-uppgradering enligt GORALISTA.md, avsnitt 4.",
    "os_reboot": "Starta om servern och lås upp hemligheterna efteråt.",
    "os_driver": "Drivrutinsbyte enligt GORALISTA.md, avsnitt 4.",
    "os_sealed": "Kör clio-unseal.ps1 från din dator.",
    "claude_auth": "Kör claude auth login på servern, eller byt CLAUDE_CODE_OAUTH_TOKEN i .env.",
    "winget": "Uppdatera med winget upgrade på datorn.",
    "winget_stale": "Kontrollera uppgiften Clio winget-rapport på datorn.",
    "dependabot_alert": "Uppgradera paketet till den fixade versionen.",
    "dependabot_pr": "Granska och slå ihop eller stäng PR:en.",
    "git_behind": "git pull --ff-only på servern, när lokala ändringar är utredda.",
    "drift": "Felsök enheten eller containern.",
    "baslinje": "Rätta avvikelsen på servern, eller ändra BASLINJE_ELITEDESK.md om det är så det ska vara.",
    "stale": "Bygg om med senaste basimagen.",
    "eol": "Planera uppgradering före supportslut.",
    "probe_error": "Kontrollen fungerar inte: felsök den.",
}

CATEGORIES = {
    "dependabot_alert": "säkerhet", "os_apt": "säkerhet", "os_sealed": "säkerhet",
    "claude_auth": "drift",
    "update": "uppgradering", "stale": "uppgradering", "eol": "uppgradering", "os_eol": "uppgradering",
    "os_driver": "uppgradering", "os_reboot": "uppgradering",
    "winget": "uppgradering", "winget_stale": "drift",
    "major": "bevakning", "next_branch": "bevakning",
    "dependabot_pr": "beroenden", "pip": "beroenden",
    "drift": "drift", "baslinje": "drift", "git_behind": "drift", "probe_error": "drift",
}

_OS_ROWS = {  # kind -> (början på översiktsraden, text som visar att kontrollen lyckades)
    "os_eol": ("Ubuntu ", "support till"),
    "os_apt": ("Ubuntu apt", "väntar"),
    "os_reboot": ("Ubuntu kärna", "omstart"),
    "os_driver": ("NVIDIA-drivrutin", "senaste som stödjer"),
    "os_sealed": ("Hemligheter", ""),
    "claude_auth": ("Claude-inloggning", "fungerar"),
}


def ledger_path() -> Path:
    return Path(os.environ.get("VWATCH_LEDGER", str(DEFAULT_PATH)))


def load(path: Path | None = None) -> dict:
    """En trasig fil ger fel i stället för en tom lista: historiken får inte skrivas över."""
    path = path or ledger_path()
    if not path.exists():
        return {"schema": SCHEMA, "updated": "", "items": {}, "runs": []}
    return json.loads(path.read_text(encoding="utf-8"))


def save(ledger: dict, path: Path | None = None) -> None:
    path = path or ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(ledger, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def item_id(finding: Finding) -> str:
    """Stabil nyckel utan versionsnummer: en ny patchrelease är samma punkt, inte en ny."""
    kind, key = finding.kind, finding.key
    if kind == "dependabot_alert":                    # dep_alert:repo:eco/paket:antal:max
        return key.rsplit(":", 2)[0]
    if kind == "dependabot_pr":
        return key
    if kind == "drift":                               # drift:down:namn:datum
        return ":".join(key.split(":")[:3])
    if kind == "major":                               # major:uppström:version
        return key.rsplit(":", 1)[0]
    if kind in ("probe_error", "baslinje"):
        return key
    return f"{kind}:{finding.service}"


def scope_of(finding: Finding, pip_envs: set[str]) -> str:
    """Vilken kontroll som måste ha lyckats för att punkten ska få stängas."""
    kind, service = finding.kind, finding.service
    if finding.key.startswith(("dependabot_", "dep_")):
        return "dependabot"
    if kind in _OS_ROWS:
        return kind
    if kind in ("winget", "winget_stale"):
        return f"winget:{service}"
    if kind in ("drift", "major", "baslinje"):
        return kind
    if kind == "git_behind":
        return f"git:{service}"
    if kind == "pip" or service in pip_envs:
        return f"pip:{service}"
    return f"svc:{service}"


def checked_scopes(registry: dict, findings: list[Finding], overview: list[str],
                   pip_checked: set[str], inventory_errors: list[str]) -> set[str]:
    """Kontrollerna som gick igenom utan fel i den här körningen."""
    errors = [f for f in findings if f.kind == "probe_error"]
    failed = {f.service for f in errors}
    services = [s["name"] for s in registry.get("services", [])]
    scopes = {f"svc:{name}" for name in services if name not in failed}
    scopes |= {f"git:{r['name']}" for r in registry.get("git_repos", []) if r["name"] not in failed}
    scopes |= {f"pip:{name}" for name in pip_checked if name not in failed}
    if not any(f.key.startswith("dependabot_error:") for f in errors):
        scopes.add("dependabot")
    if not failed.intersection(services):
        scopes.add("major")
    if not inventory_errors:
        scopes.add("drift")
    if not any(f.key.startswith("baslinje:fel:") for f in findings):
        scopes.add("baslinje")
    scopes |= {f"winget:{host}" for host in winget_checks.fresh_hosts(overview)}
    for kind, (prefix, proof) in _OS_ROWS.items():
        if any(row.strip().startswith(prefix) and proof in row for row in overview):
            scopes.add(kind)
    return scopes


def _new_item(finding: Finding, ident: str, today: date, first_seen: str | None) -> dict:
    status = "watching" if finding.kind in WATCH_KINDS else "open"
    return {"id": ident, "kind": finding.kind, "category": CATEGORIES.get(finding.kind, "drift"),
            "service": finding.service, "status": status, "first_seen": first_seen or today.isoformat(),
            "resolved_on": "", "severity": "", "action": "", "title": "", "notes": []}


def _refresh(item: dict, finding: Finding, assessments: dict[str, Assessment], today: date) -> None:
    assessed = assessments.get(finding.key)
    unchanged = item["title"] == finding.title
    if assessed and assessed.action:
        item["action"] = assessed.action
    elif not (unchanged and item["action"]):
        item["action"] = ACTIONS.get(finding.kind, "")
    if assessed or not (unchanged and item["severity"]):
        item["severity"] = report.severity(finding, assessments)
    item.update(title=finding.title, last_seen=today.isoformat(), url=finding.url)
    if finding.kind == "winget":            # kommandona ska stå i listan varje gång, inte bara när de är nya
        item["detail"] = finding.detail


def _is_gone(item: dict, containers: dict) -> bool:
    """'Container nere' syns bara i en körning (jämförelsen flyttar fram), så den kräver att containern är uppe."""
    if item["id"].startswith("drift:down:"):
        return containers.get(item["service"]) == "up"
    return True


def update(ledger: dict, findings: list[Finding], assessments: dict[str, Assessment], today: date,
           scopes: set[str], pip_envs: set[str], reported: dict | None = None,
           containers: dict | None = None) -> None:
    """Lägg till nya punkter, uppdatera kvarvarande och stäng dem vars kontroll lyckats utan att se dem."""
    items = ledger["items"]
    seen: set[str] = set()
    for finding in findings:
        if finding.key.startswith("drift:new:"):      # engångshändelse, inget att åtgärda
            continue
        ident = item_id(finding)
        seen.add(ident)
        item = items.get(ident)
        if item and item["status"] == "resolved":     # återkommen: spara förra omgången för statistiken
            old_id = f"{ident}@{item['resolved_on']}"
            items[old_id] = {**item, "id": old_id}
            item = None
        if item is None:
            first = ((reported or {}).get(finding.key) or "")[:10]
            item = items[ident] = _new_item(finding, ident, today, first)
        item["scope"] = scope_of(finding, pip_envs)
        _refresh(item, finding, assessments, today)

    for ident, item in items.items():
        if ident in seen or item["status"] == "resolved" or item.get("scope") not in scopes:
            continue
        if _is_gone(item, containers or {}):
            item.update(status="resolved", resolved_on=today.isoformat())


def record_run(ledger: dict, now: datetime, services: int, failed_checks: int) -> None:
    """En rad per dygn för statistiken: vad vi bevakade, hittade och löste."""
    day = now.date().isoformat()
    items = ledger["items"].values()
    row = {"date": day, "services": services, "failed_checks": failed_checks,
           "open": sum(i["status"] == "open" for i in items),
           "watching": sum(i["status"] == "watching" for i in items),
           "found": sum(i["first_seen"] == day for i in items),
           "resolved": sum(i["resolved_on"] == day for i in items)}
    ledger["runs"] = [r for r in ledger["runs"] if r["date"] != day][-(MAX_RUNS - 1):] + [row]
    ledger["updated"] = now.isoformat(timespec="seconds")


def open_items(ledger: dict) -> list[dict]:
    found = [i for i in ledger["items"].values() if i["status"] == "open"]
    return sorted(found, key=lambda i: (report.URGENCY_ORDER.get(i["severity"], 3), i["first_seen"], i["id"]))


def render(ledger: dict, today: date) -> list[str]:
    """Göralistan som text till mailet."""
    pending = open_items(ledger)
    lines = [f"GÖRALISTA per {today.isoformat()}: {len(pending)} öppna"]
    for item in pending:
        age = (today - date.fromisoformat(item["first_seen"])).days
        since = "NY" if age == 0 else f"{age} d"
        lines.append(f"  {report.SEVERITY_MARK.get(item['severity'], '•')} [{since}] {item['title']}")
        lines.append(f"      {item['action']}  ({item['id']})")
        lines += [f"        {row}" for row in item.get("detail", "").splitlines()]
        if item["notes"]:
            last = item["notes"][-1]
            lines.append(f"      Notering {last['date']}: {last['text']}")

    cutoff = (today - timedelta(days=RECENT_DAYS)).isoformat()
    recent = [i for i in ledger["items"].values() if i["status"] == "resolved" and i["resolved_on"] >= cutoff]
    if recent:
        lines += ["", f"LÖSTA senaste {RECENT_DAYS} dagarna"]
        lines += [f"  ✅ {i['resolved_on']}  {i['title']}" for i in sorted(recent, key=lambda i: i["resolved_on"])]
    watching = sum(i["status"] == "watching" for i in ledger["items"].values())
    if watching:
        lines += ["", f"Bevakas utan planerad åtgärd: {watching} punkter (se Odoo)."]
    return lines


def add_note(ledger: dict, ident: str, text: str, today: date, resolve: bool = False) -> None:
    """Notera vad som gjorts på en punkt; `resolve` stänger den för hand."""
    if ident not in ledger["items"]:
        raise KeyError(f"okänd punkt: {ident}")
    item = ledger["items"][ident]
    item["notes"].append({"date": today.isoformat(), "text": text})
    if resolve:
        item.update(status="resolved", resolved_on=today.isoformat())
