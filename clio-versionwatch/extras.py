"""
extras.py — kontroller som inte är "tjänst mot uppströmsrelease".

    git_behind     serverns git-checkout ligger efter origin (`git fetch` + räkna commits)
    python_image   testbildens Python (Dockerfile) skiljer sig från serverns venv
    pip_outdated   Python-paket med nyare huvudversion i en venv (rapporteras högst en gång i veckan)

Båda går via injicerbart `run`, och ändrar aldrig något i arbetskatalogen (fetch uppdaterar bara refs).
"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Callable

from probes import ProbeError, run_command
from versions import BUMP_MAJOR, Finding, compare, parse_version

PIP_MAX_LISTED = 15
REPO_ROOT = Path(__file__).resolve().parent.parent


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


def python_image(name: str, python: str, dockerfile: str, run: Callable = run_command,
                 root: Path = REPO_ROOT) -> list[Finding]:
    """Ersätter Dependabots spärrade Python-höjningar: säg till när servern och testbilden går isär."""
    try:
        server = run([python, "-c", "import sys; print('%d.%d' % sys.version_info[:2])"]).strip()
        image = re.search(r"^FROM python:(\d+\.\d+)", (root / dockerfile).read_text(encoding="utf-8"), re.M)
        if not image:
            raise ValueError(f"ingen 'FROM python:X.Y' i {dockerfile}")
    except (ProbeError, OSError, ValueError) as exc:
        return [Finding("probe_error", name, f"probe_error:{name}:python",
                        f"{name}: Python-jämförelsen misslyckades ({exc})")]
    if image.group(1) == server:
        return []
    return [Finding("drift", name, f"drift:pyimage:{name}",
                    f"{dockerfile} har Python {image.group(1)} men {name} har {server}: ändra FROM-raden",
                    remind_days=14)]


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
