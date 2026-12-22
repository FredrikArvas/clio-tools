"""
versions.py — versionstolkning, jämförelse och datamodeller för clio-versionwatch.

Ren logik utan I/O, så att den går att testa utan server eller nätverk.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

_NUM = re.compile(r"\d+(?:\.\d+)*")
_STABLE_TAG = re.compile(r"^v?\d+(?:\.\d+)*$")

BUMP_CURRENT = "current"
BUMP_AHEAD = "ahead"
BUMP_PATCH = "patch"
BUMP_MINOR = "minor"
BUMP_MAJOR = "major"


def parse_version(text) -> tuple[int, ...] | None:
    """Första punktseparerade talföljden i texten: 'v1.12.37' -> (1, 12, 37)."""
    match = _NUM.search(str(text or ""))
    if not match:
        return None
    return tuple(int(part) for part in match.group(0).split("."))


def is_stable_tag(tag: str) -> bool:
    """True för 'v1.2.3' och '5.26.1', false för 'v1.2.3-rc1', 'beta' osv."""
    return bool(_STABLE_TAG.match(tag or ""))


def _pad(a: tuple[int, ...], b: tuple[int, ...]) -> tuple[tuple[int, ...], tuple[int, ...]]:
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)), b + (0,) * (n - len(b))


def compare(running: tuple[int, ...], latest: tuple[int, ...]) -> str:
    """Hur långt efter ligger `running` jämfört med `latest`?"""
    r, l = _pad(running, latest)
    if l == r:
        return BUMP_CURRENT
    if l < r:
        return BUMP_AHEAD
    if l[0] != r[0]:
        return BUMP_MAJOR
    if len(r) > 1 and l[1] != r[1]:
        return BUMP_MINOR
    return BUMP_PATCH


def expand_cycle(template: str, running: tuple[int, ...]) -> str:
    """Fyller i '{major}' / '{major_minor}' i en endoflife-cykel."""
    major = str(running[0])
    major_minor = ".".join(str(p) for p in (running + (0,))[:2])
    return template.replace("{major_minor}", major_minor).replace("{major}", major)


def parse_date(value) -> date | None:
    """'2026-11-23' eller '20261123' -> date. Allt annat -> None."""
    digits = re.sub(r"\D", "", str(value or "").strip()[:10])
    if len(digits) < 8:
        return None
    try:
        return date(int(digits[0:4]), int(digits[4:6]), int(digits[6:8]))
    except ValueError:
        return None


# ── Datamodeller ─────────────────────────────────────────────────────────────

@dataclass
class Reading:
    """Det en probe läst från en körande tjänst."""
    version: str
    build_date: date | None = None


@dataclass
class Release:
    version: str
    date: str = ""
    notes: str = ""
    url: str = ""

    @property
    def parsed(self) -> tuple[int, ...] | None:
        return parse_version(self.version)


@dataclass
class Upstream:
    releases: list[Release] = field(default_factory=list)
    eol: date | None = None
    branch_date: date | None = None
    next_branch_exists: bool = False


@dataclass
class Finding:
    """Något som är värt att rapportera. `key` används för att inte rapportera samma sak två gånger."""
    kind: str                 # update | major | eol | stale | next_branch | probe_error | upstream_error | git_behind | pip
    service: str
    key: str
    title: str
    running: str = ""
    latest: str = ""
    bump: str = ""
    detail: str = ""
    url: str = ""
    notes: str = ""           # release notes till Claude-bedömningen
    context: str = ""         # vad tjänsten används till hos oss
    remind_days: int = 7
    rank: int = 9             # sorteringsordning inom en rubrik (0 = mest akut), t.ex. Dependabot-allvarlighet
