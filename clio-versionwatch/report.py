"""
report.py — bygg mailtext (ren text, svenska) av fynd, bedömningar och översikt.
"""

from __future__ import annotations

from datetime import date

from assess import Assessment
from versions import Finding

SECTIONS = (
    ("dependabot_alert", "Dependabot — säkerhetsalerts"),
    ("drift", "Servern — avvikelser (systemkartan)"),
    ("dependabot_pr", "Dependabot — öppna uppgraderingsförslag (PR)"),
    ("update", "Nya releaser (samma huvudversion)"),
    ("major", "Ny huvudversion finns"),
    ("eol", "Supportslut"),
    ("stale", "Rullande release ligger efter"),
    ("next_branch", "Ny huvudgren"),
    ("git_behind", "Git-checkout ligger efter"),
    ("pip", "Python-beroenden"),
    ("probe_error", "Kontroller som misslyckades"),
)
URGENCY_ORDER = {"hög": 0, "medel": 1, "låg": 2, "": 3}


def _urgency_of(finding: Finding, assessments: dict[str, Assessment]) -> str:
    found = assessments.get(finding.key)
    return found.urgency if found else ""


def top_urgency(findings: list[Finding], assessments: dict[str, Assessment]) -> str:
    urgencies = [_urgency_of(f, assessments) for f in findings if _urgency_of(f, assessments)]
    return min(urgencies, key=lambda u: URGENCY_ORDER[u]) if urgencies else ""


def subject(today: date, findings: list[Finding], assessments: dict[str, Assessment]) -> str:
    top = top_urgency(findings, assessments)
    suffix = f", högsta brådska: {top}" if top else ""
    if any(f.kind == "dependabot_alert" and f.rank == 0 for f in findings):
        suffix += ", KRITISK säkerhetsalert"
    return f"Versionsbevakning {today.isoformat()}: {len(findings)} nytt{suffix}"


def _render_finding(finding: Finding, assessments: dict[str, Assessment]) -> list[str]:
    lines = [f"• {finding.title}"]
    found = assessments.get(finding.key)
    if found:
        lines.append(f"  Brådska: {found.urgency}. {found.summary}")
        if found.action:
            lines.append(f"  Åtgärd: {found.action}")
    if finding.detail and finding.kind in ("pip", "stale", "dependabot_alert"):
        lines.extend(f"  {line}" for line in finding.detail.split("\n"))
    if finding.url:
        lines.append(f"  {finding.url}")
    return lines


def build_body(today: date, findings: list[Finding], assessments: dict[str, Assessment],
               overview: list[str], assess_error: str = "") -> str:
    lines = [f"Versionsbevakning för EliteDesk, {today.isoformat()}", ""]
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
    lines += ["", "Rapporterar bara nya fynd; ouppdaterade påminns efter 7–90 dagar beroende på typ.",
              "Källa: clio-versionwatch på EliteDesk."]
    return "\n".join(lines)
