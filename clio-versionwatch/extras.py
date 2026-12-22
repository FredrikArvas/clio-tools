"""
extras.py — kontroller som inte är "tjänst mot uppströmsrelease".

    git_behind     serverns git-checkout ligger efter origin (`git fetch` + räkna commits)
    pip_outdated   Python-paket med nyare huvudversion i en venv (rapporteras högst en gång i veckan)

Båda går via injicerbart `run`, och ändrar aldrig något i arbetskatalogen (fetch uppdaterar bara refs).
"""

from __future__ import annotations

import json
from datetime import date
from typing import Callable

from probes import ProbeError, run_command
from versions import BUMP_MAJOR, Finding, compare, parse_version

PIP_MAX_LISTED = 15


def git_behind(name: str, path: str, branch: str, run: Callable = run_command) -> list[Finding]:
    try:
        run(["git", "-C", path, "fetch", "--quiet", "origin", branch], timeout=60)
        behind = int(run(["git", "-C", path, "rev-list", "--count", f"HEAD..origin/{branch}"]).strip())
    except (ProbeError, ValueError) as exc:
        return [Finding("probe_error", name, f"probe_error:{name}", f"{name}: git-kontrollen misslyckades ({exc})")]
    if behind == 0:
        return []
    head = run(["git", "-C", path, "rev-parse", "--short", f"origin/{branch}"]).strip()
    return [Finding("git_behind", name, f"git_behind:{name}:{head}",
                    f"{name}: {behind} commit(s) efter origin/{branch} (origin är {head})",
                    detail=f"{behind} commits", remind_days=3)]


def pip_key(name: str, today: date) -> str:
    year, week, _ = today.isocalendar()
    return f"pip:{name}:{year}-W{week:02d}"


def pip_outdated(name: str, python: str, today: date, run: Callable = run_command) -> list[Finding]:
    """Paket vars senaste version har högre huvudversion än den installerade."""
    try:
        data = json.loads(run([python, "-m", "pip", "list", "--outdated", "--format=json"], timeout=300))
    except (ProbeError, ValueError) as exc:
        return [Finding("probe_error", name, f"probe_error:{name}", f"{name}: pip-kontrollen misslyckades ({exc})")]
    majors = []
    for pkg in data:
        have, latest = parse_version(pkg.get("version")), parse_version(pkg.get("latest_version"))
        if have and latest and compare(have, latest) == BUMP_MAJOR:
            majors.append(f"{pkg['name']} {pkg['version']} → {pkg['latest_version']}")
    if not majors:
        return []
    shown = sorted(majors)[:PIP_MAX_LISTED]
    more = f" (+{len(majors) - len(shown)} till)" if len(majors) > len(shown) else ""
    return [Finding("pip", name, pip_key(name, today),
                    f"{name}: {len(majors)} Python-paket har ny huvudversion",
                    detail="; ".join(shown) + more, remind_days=7)]
