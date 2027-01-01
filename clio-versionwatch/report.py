"""
report.py — bygg mailtext (ren text, svenska) av fynd, bedömningar och översikt.
"""

from __future__ import annotations

from datetime import date

from assess import Assessment
from versions import Finding

SECTIONS = (
    ("os_sealed", "Servern är förseglad — hemligheter saknas"),
    ("claude_auth", "Claude — inloggningen nekas"),
    ("baslinje", "Servern — avvikelser från baslinjen"),
    ("dependabot_alert", "Dependabot — säkerhetsalerts"),
    ("drift", "Servern — avvikelser (systemkartan)"),
    ("dependabot_pr", "Dependabot — öppna uppgraderingsförslag (PR)"),
    ("update", "Nya releaser (samma huvudversion)"),
    ("major", "Ny huvudversion finns"),
    ("eol", "Supportslut"),
    ("stale", "Rullande release ligger efter"),
    ("next_branch", "Ny huvudgren"),
    ("os_reboot", "Ubuntu — omstart krävs"),
    ("os_apt", "Ubuntu — väntande uppdateringar"),
    ("os_driver", "NVIDIA-drivrutin"),
    ("os_eol", "Ubuntu — supportslut"),
    ("winget", "Datorer — program att uppdatera"),
    ("winget_stale", "Datorer — rapport uteblir"),
    ("git_behind", "Git-checkout ligger efter"),
    ("pip", "Python-beroenden"),
    ("probe_error", "Kontroller som misslyckades"),
)
URGENCY_ORDER = {"hög": 0, "medel": 1, "låg": 2, "": 3}
SEVERITY_MARK = {"hög": "🔴", "medel": "🟡", "låg": "🟢"}
SEVERITY_LABEL = {"hög": "HÖG", "medel": "MEDEL", "låg": "LÅG"}


def severity(finding: Finding, assessments: dict[str, Assessment]) -> str:
    """Allvarlighet hög|medel|låg. Claudes bedömning går först; saknas den (bara update/major bedöms)
    härleds den deterministiskt från typen av fynd."""
    found = assessments.get(finding.key)
    if found and found.urgency in SEVERITY_MARK:
        return found.urgency
    kind = finding.kind
    if kind in ("os_sealed", "claude_auth"):
        return "hög"
    if kind == "baslinje":
        return "hög" if finding.rank == 0 else "medel"
    if kind == "dependabot_alert":
        return "hög" if finding.rank <= 1 else "medel" if finding.rank == 2 else "låg"
    if kind == "os_apt":
        return "hög" if ", 0 säkerhet" not in finding.title and "varav 0 säkerhet" not in finding.title else "låg"
    if kind in ("os_eol", "eol"):
        return "hög" if "har passerat" in finding.title else "medel"
    if kind in ("os_reboot", "stale", "probe_error", "drift", "winget_stale"):
        return "medel"
    return "låg"


def top_severity(findings: list[Finding], assessments: dict[str, Assessment]) -> str:
    levels = [severity(f, assessments) for f in findings]
    return min(levels, key=lambda u: URGENCY_ORDER[u]) if levels else ""


def _urgency_of(finding: Finding, assessments: dict[str, Assessment]) -> str:
    found = assessments.get(finding.key)
    return found.urgency if found else ""


def top_urgency(findings: list[Finding], assessments: dict[str, Assessment]) -> str:
    urgencies = [_urgency_of(f, assessments) for f in findings if _urgency_of(f, assessments)]
    return min(urgencies, key=lambda u: URGENCY_ORDER[u]) if urgencies else ""


def subject(today: date, findings: list[Finding], assessments: dict[str, Assessment],
            open_levels: list[str] | None = None) -> str:
    levels = [severity(f, assessments) for f in findings] + [u for u in open_levels or [] if u in SEVERITY_MARK]
    top = min(levels, key=lambda u: URGENCY_ORDER[u]) if levels else ""
    mark = f"{SEVERITY_MARK[top]} {SEVERITY_LABEL[top]} · " if top else ""
    suffix = ""
    if any(f.kind == "baslinje" and f.rank == 0 for f in findings):
        suffix = ", LARM från baslinjen"
    if any(f.kind == "dependabot_alert" and f.rank == 0 for f in findings):
        suffix += ", KRITISK säkerhetsalert"
    pending = "" if open_levels is None else f", {len(open_levels)} öppna"
    return f"{mark}Versionsbevakning {today.isoformat()}: {len(findings)} nytt{pending}{suffix}"


def _render_finding(finding: Finding, assessments: dict[str, Assessment]) -> list[str]:
    lines = [f"• {SEVERITY_MARK[severity(finding, assessments)]} {finding.title}"]
    found = assessments.get(finding.key)
    if found:
        lines.append(f"  Brådska: {found.urgency}. {found.summary}")
        if found.action:
            lines.append(f"  Åtgärd: {found.action}")
    if finding.detail and finding.kind in ("pip", "stale", "dependabot_alert", "os_apt", "os_driver", "os_reboot", "os_sealed", "claude_auth"):
        lines.extend(f"  {line}" for line in finding.detail.split("\n"))
    if finding.url:
        lines.append(f"  {finding.url}")
    return lines


def build_body(today: date, findings: list[Finding], assessments: dict[str, Assessment],
               overview: list[str], assess_error: str = "", todo_path: str = "",
               todo_lines: list[str] | None = None) -> str:
    top = top_severity(findings, assessments)
    head = f"Versionsbevakning för EliteDesk, {today.isoformat()}"
    if top:
        head += f" — högsta allvarlighet: {SEVERITY_MARK[top]} {SEVERITY_LABEL[top]}"
    lines = [head, "", "Förklaring: 🔴 hög (åtgärda snart)  🟡 medel (planera)  🟢 låg (rutin)", ""]
    if todo_lines:
        lines += [*todo_lines, ""]
    if findings:
        lines += ["NYTT SEDAN SIST", ""]
    for kind, heading in SECTIONS:
        group = sorted((f for f in findings if f.kind == kind),
                       key=lambda f: (URGENCY_ORDER[_urgency_of(f, assessments)], f.rank, f.service))
        if not group:
            continue
        lines.append(heading.upper())
        for finding in group:
            lines.extend(_render_finding(finding, assessments))
        lines.append("")
    if assess_error:
        lines += [f"OBS: Claude-bedömningen saknas i dag ({assess_error}). Fynden ovan är ändå korrekta.", ""]
    lines.append("ÖVERSIKT — alla bevakade tjänster")
    lines.extend(overview)
    if todo_path:
        lines += ["", "ARBETA AV LISTAN — be en session:",
                  f"  \"Läs rutinen {todo_path} på EliteDesk (ssh clioadmin@100.107.127.104), \"",
                  "  \"kör vwatch.py --lista och arbeta av de öppna punkterna.\""]
    lines += ["", "Mail skickas så länge något är nytt eller öppet på göralistan.",
              "Källa: clio-versionwatch på EliteDesk."]
    return "\n".join(lines)
