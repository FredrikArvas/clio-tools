"""
checker.py — jämför körande version mot uppströms och skapar Finding-objekt.

Ren logik: tar in en Reading och en Upstream, ger tillbaka en lista Findings.
Regler:
    update   nyare release med samma huvudversion (patch/minor)
    major    nyare release med högre huvudversion — informationsrapport, rapporteras en gång
    eol      supportslut inom EOL_WARN_DAYS dagar (eller redan passerat)
    stale    rullande release (Odoo) vars bygge är äldre än `max_age_days` mot grenens topp
    next_branch  ny huvudgren finns uppströms
"""

from __future__ import annotations

from datetime import date

from versions import (
    BUMP_MAJOR,
    Finding,
    Reading,
    Release,
    Upstream,
    compare,
    parse_version,
)

EOL_WARN_DAYS = 180
NOTES_PER_FINDING = 4
NOTES_BUDGET_CHARS = 6000        # per fynd; första körningen bedömer ~15 fynd i ett anrop


def _notes_between(releases: list[Release], running: tuple[int, ...], latest: tuple[int, ...]) -> str:
    """Release notes för versionerna efter `running` och upp till `latest`, nyaste först."""
    chosen = []
    for rel in releases:
        parsed = rel.parsed
        newer_than_running = parsed and compare(running, parsed) not in ("current", "ahead")
        not_beyond_latest = parsed and compare(parsed, latest) != "ahead"
        if newer_than_running and not_beyond_latest:
            chosen.append((parsed, rel))
    chosen.sort(key=lambda pair: pair[0], reverse=True)
    parts, used = [], 0
    for _, rel in chosen[:NOTES_PER_FINDING]:
        if not rel.notes:
            continue
        piece = f"### {rel.version} ({rel.date})\n{rel.notes}\n"
        if used + len(piece) > NOTES_BUDGET_CHARS:
            break
        parts.append(piece)
        used += len(piece)
    return "\n".join(parts)


def evaluate(name: str, reading: Reading, upstream: Upstream, today: date,
             context: str = "", max_age_days: int | None = None) -> list[Finding]:
    running = parse_version(reading.version)
    if running is None:
        return [Finding("probe_error", name, f"probe_error:{name}",
                        f"{name}: kunde inte tolka versionen {reading.version!r}")]

    findings: list[Finding] = []
    releases = [r for r in upstream.releases if r.parsed]

    same_major = [r for r in releases if r.parsed[0] == running[0] and compare(running, r.parsed) not in ("current", "ahead")]
    if same_major:
        best = max(same_major, key=lambda r: r.parsed)
        bump = compare(running, best.parsed)
        findings.append(Finding(
            "update", name, f"update:{name}:{best.version}",
            f"{name}: {reading.version} → {best.version} ({bump})",
            running=reading.version, latest=best.version, bump=bump, url=best.url,
            notes=_notes_between(releases, running, best.parsed), context=context))

    newer_major = [r for r in releases if compare(running, r.parsed) == BUMP_MAJOR]
    if newer_major:
        best = max(newer_major, key=lambda r: r.parsed)
        findings.append(Finding(
            "major", name, f"major:{name}:{best.version}",
            f"{name}: ny huvudversion finns — {best.version} (vi kör {reading.version})",
            running=reading.version, latest=best.version, bump=BUMP_MAJOR, url=best.url,
            notes=_notes_between(releases, running, best.parsed), context=context, remind_days=30))

    if upstream.eol:
        days_left = (upstream.eol - today).days
        if days_left <= EOL_WARN_DAYS:
            state = "har passerat" if days_left < 0 else f"om {days_left} dagar"
            findings.append(Finding(
                "eol", name, f"eol:{name}:{upstream.eol.isoformat()}",
                f"{name} {reading.version}: supportslut {upstream.eol.isoformat()} ({state})",
                running=reading.version, detail=f"EOL {upstream.eol.isoformat()}",
                context=context, remind_days=30))

    if max_age_days and reading.build_date and upstream.branch_date:
        behind = (upstream.branch_date - reading.build_date).days
        if behind > max_age_days:
            findings.append(Finding(
                "stale", name, f"stale:{name}:{upstream.branch_date.strftime('%Y-%m')}",
                f"{name}: bygget {reading.build_date.isoformat()} ligger {behind} dagar efter grenens topp "
                f"({upstream.branch_date.isoformat()})",
                running=reading.version, detail=f"{behind} dagar", context=context, remind_days=30))

    if upstream.next_branch_exists:
        findings.append(Finding(
            "next_branch", name, f"next_branch:{name}",
            f"{name}: ny huvudgren finns uppströms", running=reading.version, context=context, remind_days=90))

    return findings
