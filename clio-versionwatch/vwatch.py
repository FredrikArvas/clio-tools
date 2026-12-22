#!/usr/bin/env python3
"""
clio-versionwatch — daglig bevakning av att våra tjänster kör senaste release.

Flöde:  registry.yaml → läs körande version → hämta senaste release → jämför → (nya fynd) →
        Claude bedömer brådska → mail → state sparas.  Inga nya fynd = inget mail, inga tokens.

Körning:
    python vwatch.py --dry-run             # visa rapporten, ändra ingenting
    python vwatch.py --dry-run --assess    # som ovan men med Claude-bedömning
    python vwatch.py                       # skarpt: bedöm, mejla, spara state
    python vwatch.py --only Qdrant         # bara en tjänst

Miljö (valfritt, i ~/19.0/clio-tools/.env):
    GITHUB_TOKEN        höjer GitHubs rate limit (60/h utan)
    VWATCH_PING_URL     healthchecks.io-URL; pingas efter lyckad körning, /fail vid krasch
    VWATCH_MAIL_TO      mottagare (default fredrik@arvas.se)
    VWATCH_STATE        state-fil (default ~/logs/versionwatch_state.json)
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import urllib.request
from datetime import date, datetime
from pathlib import Path
from typing import Callable

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

import assess as assess_mod  # noqa: E402
import checker  # noqa: E402
import dependabot  # noqa: E402
import extras  # noqa: E402
import os_checks
import mailer  # noqa: E402
import probes  # noqa: E402
import report  # noqa: E402
import state as state_mod  # noqa: E402
import sysmap  # noqa: E402
import upstream  # noqa: E402
from versions import Finding, parse_version  # noqa: E402

__version__ = "0.1.0"
REGISTRY = Path(__file__).resolve().parent / "registry.yaml"
ERROR_KINDS = ("probe_error",)
ERRORS_BEFORE_REPORTING = 2          # tillfälliga nätfel ska inte ge mail

log = logging.getLogger("versionwatch")


def _error(kind_key: str, name: str, text: str) -> Finding:
    return Finding("probe_error", name, f"{kind_key}:{name}", f"{name}: {text}")


def check_service(svc: dict, host: str, today: date, cache: dict,
                  read: Callable = probes.read_version,
                  fetch: Callable = upstream.fetch_upstream) -> tuple[list[Finding], str, str]:
    """Returnerar (fynd, körande version, statustext för översikten)."""
    name = svc["name"]
    try:
        reading = read(svc["probe"], host=host)
    except probes.ProbeError as exc:
        return [_error("probe_error", name, f"kunde inte läsa körande version ({exc})")], "?", "FEL: ej läsbar"
    running = parse_version(reading.version)
    if running is None:
        return [_error("probe_error", name, f"kunde inte tolka versionen {reading.version!r}")], reading.version, "FEL"

    cache_key = (json.dumps(svc["upstream"], sort_keys=True), running[:2])
    try:
        if cache_key not in cache:
            cache[cache_key] = fetch(svc["upstream"], running=running)
        up = cache[cache_key]
    except upstream.UpstreamError as exc:
        return [_error("upstream_error", name, f"kunde inte hämta senaste release ({exc})")], reading.version, "FEL: uppström"

    findings = checker.evaluate(name, reading, up, today, context=svc.get("context", ""),
                                max_age_days=svc.get("max_age_days"))
    ident = svc["upstream"].get("repo") or svc["upstream"].get("product", name)
    for finding in findings:
        if finding.kind == "major":      # samma nya huvudversion gäller alla tjänster med samma uppström
            finding.key = f"major:{ident}:{finding.latest}"
    status = "aktuell"
    for finding in findings:
        if finding.kind == "update":
            status = f"uppdatering finns → {finding.latest} ({finding.bump})"
            break
        if finding.kind == "stale":
            status = "ligger efter grenen"
    return findings, reading.version, status


def merge_duplicate_majors(findings: list[Finding]) -> list[Finding]:
    """Tre PostgreSQL-databaser med samma nya huvudversion blir ett fynd, inte tre."""
    firsts: dict[str, Finding] = {}
    others: dict[str, list[str]] = {}
    out: list[Finding] = []
    for finding in findings:
        if finding.kind == "major" and finding.key in firsts:
            others[finding.key].append(f"{finding.service} ({finding.running})")
            continue
        if finding.kind == "major":
            firsts[finding.key], others[finding.key] = finding, []
        out.append(finding)
    for key, names in others.items():
        if names:
            firsts[key].title += f"  [gäller även: {', '.join(names)}]"
    return out


def collect(registry: dict, today: date, only: str | None = None,
            read: Callable = probes.read_version, fetch: Callable = upstream.fetch_upstream,
            git_check: Callable = extras.git_behind, pip_check: Callable = extras.pip_outdated,
            dependabot_check: Callable = dependabot.check_all,
            sysmap_check: Callable = sysmap.check_all,
            os_check: Callable = os_checks.check_os,
            state: dict | None = None, force: bool = False,
            now: datetime | None = None) -> tuple[list[Finding], list[str]]:
    findings: list[Finding] = []
    overview: list[str] = []
    cache: dict = {}
    host = registry.get("host", "localhost")

    for svc in registry.get("services", []):
        if only and only.lower() not in svc["name"].lower():
            continue
        found, version, status = check_service(svc, host, today, cache, read, fetch)
        findings.extend(found)
        overview.append(f"  {svc['name']:<26}{version:<16}{status}")

    if not only:
        for repo in registry.get("git_repos", []):
            found = git_check(repo["name"], repo["path"], repo["branch"])
            findings.extend(found)
            behind = next((f.detail for f in found if f.kind == "git_behind"), "i fas med origin")
            overview.append(f"  {repo['name']:<26}{'git':<16}{behind}")
        for env in registry.get("python_envs", []):
            key = extras.pip_key(env["name"], today)
            if state is not None and not force and not state_mod.is_due(state, key, 7, now or datetime.now()):
                overview.append(f"  {env['name']:<26}{'pip':<16}kontrollerad denna vecka")
                continue
            found = pip_check(env["name"], env["python"], today)
            findings.extend(found)
            if not found and state is not None:      # inget att rapportera: minns ändå att veckans kontroll är gjord
                state_mod.mark_reported(state, [key], now or datetime.now())
            overview.append(f"  {env['name']:<26}{'pip':<16}"
                            f"{next((f.title.split(': ', 1)[1] for f in found if f.kind == 'pip'), 'inga stora lyft')}")
    if not only:
        found, summary = dependabot_check(registry, today)
        findings.extend(found)
        if summary:
            overview.append(f"  {'Dependabot (GitHub)':<26}{'':<16}{summary}")
        found, rows = os_check(registry.get("os"), today)
        findings.extend(found)
        overview.extend(rows)
        found, summary = sysmap_check(registry, today, state)
        findings.extend(found)
        if summary:
            overview.append(f"  {'Systemkarta':<26}{'':<16}{summary}")
    return merge_duplicate_majors(findings), overview


def select_due(findings: list[Finding], state: dict, now: datetime, force: bool) -> list[Finding]:
    """Nya eller påminnelseskyldiga fynd. Fel rapporteras först efter flera misslyckanden i rad."""
    failing = {f.key for f in findings if f.kind in ERROR_KINDS}
    counts = state_mod.bump_failures(state, failing)
    due = []
    for finding in findings:
        if finding.kind in ERROR_KINDS and counts.get(finding.key, 0) < ERRORS_BEFORE_REPORTING and not force:
            continue
        if force or state_mod.is_due(state, finding.key, finding.remind_days, now):
            due.append(finding)
    return due


def ping(url: str | None, suffix: str = "") -> None:
    if not url:
        return
    try:
        urllib.request.urlopen(url.rstrip("/") + suffix, timeout=10).read()
    except Exception as exc:  # noqa: BLE001 — ett missat ping ska inte fälla körningen
        log.warning("Ping misslyckades: %s", exc)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bevaka att tjänsterna kör senaste release")
    parser.add_argument("--registry", type=Path, default=REGISTRY)
    parser.add_argument("--dry-run", action="store_true", help="skriv ut rapporten; inget mail, ingen state")
    parser.add_argument("--assess", action="store_true", help="kör Claude-bedömning även vid --dry-run")
    parser.add_argument("--no-assess", action="store_true", help="hoppa över Claude-bedömningen")
    parser.add_argument("--no-mail", action="store_true", help="skicka inget mail (state sparas ändå)")
    parser.add_argument("--force", action="store_true", help="ignorera state: rapportera alla fynd igen")
    parser.add_argument("--only", help="bara tjänster vars namn innehåller texten")
    parser.add_argument("--systemkarta", action="store_true",
                        help="skriv bara systemkartan (SYSTEMKARTA.md) och avvikelserna; inget mail, ingen state")
    parser.add_argument("--out", help="utfil för --systemkarta (default ~/logs/SYSTEMKARTA.md)")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")

    ping_url = os.environ.get("VWATCH_PING_URL")
    try:
        _load_env()
        ping_url = os.environ.get("VWATCH_PING_URL")
        return _run(args)
    except Exception:
        log.exception("clio-versionwatch kraschade")
        ping(ping_url, "/fail")
        return 1


def _load_env() -> None:
    try:
        from dotenv import load_dotenv
        load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    except ImportError:
        pass


def _run(args) -> int:
    registry = yaml.safe_load(args.registry.read_text(encoding="utf-8"))
    now = datetime.now()
    today = now.date()
    state = state_mod.load()

    if args.systemkarta:
        if args.out:
            os.environ["VWATCH_MAP_OUT"] = args.out
        found, summary = sysmap.check_all(registry, today, state, now=now)
        print(f"Systemkarta skriven till {sysmap.output_path(registry)} — {summary}")
        for finding in found:
            print(f"  • {finding.title}")
        return 0

    findings, overview = collect(registry, today, only=args.only, state=state, force=args.force, now=now)
    due = select_due(findings, state, now, args.force)
    log.info("%d fynd totalt, %d att rapportera", len(findings), len(due))

    assessments, assess_error = {}, ""
    want_assess = not args.no_assess and (not args.dry_run or args.assess)
    if due and want_assess:
        assessments, assess_error = assess_mod.assess(due)
        if assess_error:
            log.warning("Bedömning saknas: %s", assess_error)

    if due:
        subject = report.subject(today, due, assessments)
        body = report.build_body(today, due, assessments, overview, assess_error, todo_path=registry.get("goralista", ""))
    else:
        subject, body = "", "\n".join(["Inget nytt att rapportera.", "", *overview])

    if args.dry_run:
        print(subject or "(inget mail skulle skickas)")
        print()
        print(body)
        return 0

    if due and not args.no_mail:
        mailer.send_mail(subject, body)          # kastar vid fel → fynden markeras inte som rapporterade
        log.info("Mail skickat: %s", subject)
    elif due:
        print(subject)
        print(body)

    if due and not args.no_mail:
        state_mod.mark_reported(state, [f.key for f in due], now)
    state_mod.prune(state, {f.key for f in findings})
    state["last_run"] = now.isoformat(timespec="seconds")
    state_mod.save(state)
    ping(os.environ.get("VWATCH_PING_URL"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
