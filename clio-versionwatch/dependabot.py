"""
dependabot.py — läs öppna Dependabot-alerts och Dependabot-PR:ar från GitHub via `gh`.

Serverns `gh` är inloggad (scope `repo` räcker). Inga extra tokens behövs.

Fynd:
    dependabot_alert  säkerhetsalerts, grupperade per paket (11 alerts på ett paket = ett fynd)
    dependabot_pr     öppna Dependabot-PR:ar som INTE redan nämns i ett alert-fynd

Allvarlighet styr påminnelsetiden: kritisk 3 dagar, hög 7, medel 14, låg 30.
Ingen Claude-bedömning behövs — allvarlighet och fixversion kommer redan från GitHub.
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import date
from typing import Callable

from probes import ProbeError, run_command
from versions import Finding, parse_date, parse_version

SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "moderate": 2, "low": 3}
SEVERITY_SV = {"critical": "kritisk", "high": "hög", "medium": "medel", "moderate": "medel", "low": "låg"}
REMIND_DAYS = {0: 3, 1: 7, 2: 14, 3: 30}
PR_REMIND_DAYS = 14
MAX_DETAIL_LINES = 3
BOT = "dependabot[bot]"


def expand_repos(registry: dict, run: Callable = run_command) -> list[str]:
    """`github_repos` + alla icke-arkiverade repon för varje `github_owners`, minus `github_exclude`."""
    repos = list(registry.get("github_repos") or [])
    for owner in registry.get("github_owners") or []:
        out = run(["gh", "repo", "list", owner, "--limit", "200", "--no-archived",
                   "--json", "nameWithOwner", "--jq", ".[].nameWithOwner"], timeout=60)
        repos += [line.strip() for line in out.splitlines() if line.strip()]
    exclude = set(registry.get("github_exclude") or [])
    seen: set[str] = set()
    result = []
    for repo in repos:
        if repo not in exclude and repo not in seen:
            seen.add(repo)
            result.append(repo)
    return result


def _gh_json(run: Callable, path: str) -> list:
    return json.loads(run(["gh", "api", path], timeout=60) or "[]")


def _error(repo: str, exc: Exception) -> Finding:
    return Finding("probe_error", repo, f"dependabot_error:{repo}",
                   f"{repo}: Dependabot-kontrollen misslyckades ({str(exc)[:160]})")


def check_repo(repo: str, today: date, run: Callable = run_command) -> tuple[list[Finding], int, int]:
    """Returnerar (fynd, antal alerts, antal Dependabot-PR:ar)."""
    try:
        alerts = _gh_json(run, f"repos/{repo}/dependabot/alerts?state=open&per_page=100")
    except (ProbeError, ValueError) as exc:
        if "disabled" in str(exc).lower():          # alerts avstängda i repot: inget att rapportera
            alerts = []
        else:
            return [_error(repo, exc)], 0, 0
    try:
        pulls = [p for p in _gh_json(run, f"repos/{repo}/pulls?state=open&per_page=100")
                 if (p.get("user") or {}).get("login") == BOT]
    except (ProbeError, ValueError) as exc:
        return [_error(repo, exc)], len(alerts), 0

    findings: list[Finding] = []
    covered: set[int] = set()

    by_package: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for alert in alerts:
        package = (alert.get("dependency") or {}).get("package") or {}
        by_package[(package.get("ecosystem", "?"), package.get("name", "?"))].append(alert)

    for (ecosystem, name), group in sorted(by_package.items()):
        findings.append(_alert_finding(repo, ecosystem, name, group, pulls, covered))

    for pr in pulls:
        if pr["number"] in covered:
            continue
        created = parse_date(pr.get("created_at"))
        age = (today - created).days if created else 0
        findings.append(Finding(
            "dependabot_pr", repo, f"dep_pr:{repo}:{pr['number']}",
            f"{repo}#{pr['number']}: {pr.get('title', '')} (öppen {age} dagar)",
            url=pr.get("html_url", ""), remind_days=PR_REMIND_DAYS, rank=5))
    return findings, len(alerts), len(pulls)


def _alert_finding(repo: str, ecosystem: str, name: str, group: list[dict], pulls: list[dict],
                   covered: set[int]) -> Finding:
    def severity(alert: dict) -> str:
        return (alert.get("security_advisory") or {}).get("severity", "low")

    ranked = sorted(group, key=lambda a: SEVERITY_RANK.get(severity(a), 3))
    worst = SEVERITY_RANK.get(severity(ranked[0]), 3)

    counts: dict[str, int] = defaultdict(int)
    for alert in group:
        counts[SEVERITY_SV.get(severity(alert), "låg")] += 1
    order = ["kritisk", "hög", "medel", "låg"]
    counts_text = ", ".join(f"{label} {counts[label]}" for label in order if counts[label])

    fixes = []
    for alert in group:
        fixed = ((alert.get("security_vulnerability") or {}).get("first_patched_version") or {}).get("identifier")
        if fixed and parse_version(fixed):
            fixes.append(fixed)
    fix = max(fixes, key=parse_version) if fixes else None

    matching = [p for p in pulls if name.lower() in (p.get("title") or "").lower()]
    for pull in matching:
        covered.add(pull["number"])
    pr_note = f" — PR #{matching[0]['number']} finns" if matching else " — ingen PR finns"
    fix_note = f"uppgradera till {fix}" if fix else "ingen fixad version än"

    detail = "\n".join(
        f"{SEVERITY_SV.get(severity(a), 'låg')}: {((a.get('security_advisory') or {}).get('summary') or '')[:110]}"
        for a in ranked[:MAX_DETAIL_LINES])
    if len(ranked) > MAX_DETAIL_LINES:
        detail += f"\n(+{len(ranked) - MAX_DETAIL_LINES} till)"

    numbers = [a.get("number", 0) for a in group]
    return Finding(
        "dependabot_alert", repo, f"dep_alert:{repo}:{ecosystem}/{name}:{len(group)}:{max(numbers)}",
        f"{repo}: {name} — {counts_text} → {fix_note}{pr_note}",
        latest=fix or "", detail=detail,
        url=matching[0].get("html_url", "") if matching else f"https://github.com/{repo}/security/dependabot",
        remind_days=REMIND_DAYS[worst], rank=worst)


def check_all(registry: dict, today: date, run: Callable = run_command) -> tuple[list[Finding], str]:
    """Alla bevakade repon. Returnerar (fynd, översiktsrad)."""
    if not (registry.get("github_repos") or registry.get("github_owners")):
        return [], ""
    try:
        repos = expand_repos(registry, run)
    except ProbeError as exc:
        return [Finding("probe_error", "Dependabot", "dependabot_error:repolista",
                        f"Dependabot: kunde inte lista repon ({str(exc)[:160]})")], "kunde inte läsa repolistan"
    findings: list[Finding] = []
    alerts_total = prs_total = 0
    for repo in repos:
        found, alerts, prs = check_repo(repo, today, run)
        findings.extend(found)
        alerts_total += alerts
        prs_total += prs
    return findings, f"{len(repos)} repon: {alerts_total} alerts, {prs_total} PR:ar"
