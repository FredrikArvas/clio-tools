"""
Tester för sysmap.py (systemkartan). Använder utdrag av verklig utdata från EliteDesk 2026-12-22.

Kör:  python -m pytest clio-versionwatch/tests -v
"""

from __future__ import annotations

import sys
from datetime import date, datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import sysmap  # noqa: E402
import vwatch  # noqa: E402

DOCKER = """\
pwpush|pglombardo/pwpush:2.20.3|Up 27 minutes (healthy)|80/tcp, 127.0.0.1:5100->5100/tcp|pwpush|pwpush|pwpush_default
qdrant|qdrant/qdrant:v1.21.0|Up 36 minutes|127.0.0.1:6333-6334->6333-6334/tcp|qdrant|qdrant|qdrant_default
odoo19-odoo-1|odoo19-odoo|Up 24 hours|0.0.0.0:8079->8069/tcp|odoo19|odoo|odoo19_odoo19net
odoo19-db-1|postgres:15|Up 24 hours|5432/tcp|odoo19|db|odoo19_odoo19net
mystery-1|alpine:3|Up 2 hours||||bridge
qdrant_old_20261026|94728574965d|Exited (143) 8 weeks ago||||bridge
"""

SHOW = """\
Id=clio-vigil.service
Description=Clio-Vigil UFO pipeline
ActiveState=inactive
SubState=dead
UnitFileState=disabled

Id=clio-uap-harvest.service
Description=Clio UAP harvest
ActiveState=failed
SubState=failed
UnitFileState=static

Id=clio-versionwatch.timer
Description=Clio Versionwatch — dagligen 06:45
ActiveState=active
SubState=waiting
UnitFileState=enabled
NextElapseUSecRealtime=Wed 2026-12-23 06:45:26 CET
LastTriggerUSec=n/a
TimersCalendar={ OnCalendar=*-*-* 06:45:00 ; next_elapse=Wed 2026-12-23 06:45:26 CET }

Id=clio-versionwatch.service
Description=Clio Versionwatch
ActiveState=inactive
SubState=dead
UnitFileState=static

Id=ollama.service
Description=Ollama Service
ActiveState=active
SubState=running
UnitFileState=enabled
"""

CRON = """\
0 2 * * * /home/clioadmin/odoo_backup.sh >> /mnt/wde2/Dropbox/backup/elitedeskgpu/cron.log 2>&1
0 3 * * * sudo /home/clioadmin/scripts/server-backup.sh > /dev/null 2>&1
0 7 * * * /home/clioadmin/19.0/clio-tools/.venv/bin/python /home/clioadmin/19.0/clio-tools/clio-agent-job/run.py --profile /home/clioadmin/19.0/clio-tools/clio-agent-job/profiles/richard.yaml >> /home/clioadmin/logs/clio-agent-job.log 2>&1
# AVSTANGD 2026-10-28, ska ej skriva till mem_ssf: 0 * * * * /home/clioadmin/19.0/clio-tools/clio-rag/cron_ingest_minnen.sh
*/10 * * * * curl -fsS --retry 3 https://hc-ping.com/abc > /dev/null 2>&1
15 8 * * * PYTHONPATH=/home/a:/home/b /home/clioadmin/venv/bin/python3 /home/clioadmin/obit/run.py >> /home/clioadmin/logs/o.log 2>&1
"""

DF = "Mounted on Size Used Use%\n/ 585G 314G 57%\n/mnt/wde2 3,6T 2,6T 77%\n/mnt/wde2 3,6T 2,6T 77%\n"

REGISTRY = {
    "services": [
        {"name": "Odoo", "context": "Odoo 19", "probe": {"type": "docker_exec", "container": "odoo19-odoo-1"}},
        {"name": "PG", "probe": {"type": "docker_exec", "container": "odoo19-db-1"}},
        {"name": "Qdrant", "context": "RAG", "containers": ["qdrant"], "probe": {"type": "http"}},
        {"name": "pwpush", "probe": {"type": "docker_label", "container": "pwpush"}},
    ],
    "systemkarta": {"ignore": ["qdrant_old_20261026"]},
}


def fake_run(argv, timeout=30):
    if argv[0] == "docker":
        return DOCKER
    if argv[:2] == ["systemctl", "list-unit-files"]:
        return "clio-vigil.service disabled\nclio-uap-harvest.service static\nclio-versionwatch.timer enabled\n" \
               "clio-versionwatch.service static\nollama.service enabled\n"
    if argv[:2] == ["systemctl", "show"]:
        return SHOW
    if argv[0] == "crontab":
        return CRON
    if argv[0] == "df":
        return DF
    if argv[:2] == ["git", "-C"]:
        return "abc1234\n"
    raise AssertionError(argv)


@pytest.fixture
def root(tmp_path):
    (tmp_path / "clio-vigil").mkdir()
    (tmp_path / "clio-vigil" / "CLAUDE.md").write_text("# clio-vigil — CLAUDE.md\n\nMedieövervakningspipeline: RSS → RAG.\n",
                                                       encoding="utf-8")
    (tmp_path / "clio-vigil" / "tests").mkdir()
    (tmp_path / "clio-rag").mkdir()
    (tmp_path / "clio-rag" / "README.md").write_text("# RAG\n> citat\nSemantisk sökning över minnen.\n", encoding="utf-8")
    (tmp_path / "clio-empty").mkdir()
    (tmp_path / "notes").mkdir()
    return tmp_path


def test_parse_docker_up_and_down():
    containers = sysmap.parse_docker(DOCKER)
    by = {c["name"]: c for c in containers}
    assert len(containers) == 6 and by["qdrant"]["up"] and by["qdrant"]["project"] == "qdrant"
    assert not by["qdrant_old_20261026"]["up"] and by["pwpush"]["status"].startswith("Up 27")


def test_parse_show_blocks():
    units = sysmap.parse_show(SHOW)
    assert [u["Id"] for u in units][:2] == ["clio-vigil.service", "clio-uap-harvest.service"]
    assert units[2]["TimersCalendar"].startswith("{ OnCalendar=")


def test_parse_cron_and_short_command():
    active, disabled = sysmap.parse_cron(CRON)
    whats = {c["what"] for c in active}
    assert "odoo_backup.sh" in " ".join(whats) and "scripts/server-backup.sh" in whats
    assert "clio-agent-job/run.py --profile richard.yaml" in whats
    assert "healthchecks.io-ping" in whats and any("obit/run.py" in w for w in whats)
    assert not any("PYTHONPATH" in w or "sudo" in w for w in whats)
    assert len(disabled) == 1 and "clio-rag/cron_ingest_minnen.sh" in disabled[0]


def test_scan_modules(root):
    mods = {m["name"]: m for m in sysmap.scan_modules(root)}
    assert set(mods) == {"clio-vigil", "clio-rag", "clio-empty"}
    assert mods["clio-vigil"]["claude"] and mods["clio-vigil"]["tests"]
    assert mods["clio-vigil"]["desc"].startswith("Medieövervakningspipeline")
    assert mods["clio-rag"]["desc"] == "Semantisk sökning över minnen."      # citatrad hoppas över
    assert not mods["clio-empty"]["claude"] and mods["clio-empty"]["desc"] == ""


@pytest.mark.parametrize("unit,expected", [
    ({"TimersCalendar": "{ OnCalendar=*-*-* 06:45:00 ; next_elapse=x }"}, "*-*-* 06:45:00"),
    ({"TimersCalendar": "{ OnCalendar=*-*-* *:00,10,20,30,40,50:00 ; next_elapse=x }"}, "var 10 min"),
    ({"TimersCalendar": "{ OnCalendar=*-*-* *:00,30:00 ; next_elapse=x }"}, "var 30 min"),
    ({"TimersCalendar": "{ OnCalendar=Mon *-*-* 07:00:00 ; next_elapse=x }"}, "Mon *-*-* 07:00:00"),
    ({"TimersCalendar": "", "TimersMonotonic": "{ OnUnitActiveSec=5min ; next_elapse=x }"}, "OnUnitActiveSec=5min"),
    ({}, "–"),
])
def test_schedule_is_readable(unit, expected):
    assert sysmap._schedule(unit) == expected


def test_describe_skips_boilerplate(tmp_path):
    doc = tmp_path / "CLAUDE.md"
    doc.write_text("# Titel\n\nNCC: läs ncc https://x\n**Kodord:** vigil\nKontext för LLM-assistenter.\n"
                   "- punkt\nRiktig beskrivning av modulen.\n", encoding="utf-8")
    assert sysmap._describe(doc) == "Riktig beskrivning av modulen."


def test_inventory_collects_everything(root):
    inv = sysmap.collect_inventory(root, fake_run)
    assert len(inv["containers"]) == 6 and len(inv["units"]) == 5 and len(inv["cron"]) == 5
    assert [d[0] for d in inv["disks"]] == ["/", "/mnt/wde2"]                  # dubblett borttagen
    assert inv["errors"] == []


def test_inventory_survives_failing_commands(root):
    from probes import ProbeError

    def broken(argv, timeout=30):
        raise ProbeError("nere")

    inv = sysmap.collect_inventory(root, broken)
    assert inv["containers"] == [] and len(inv["errors"]) >= 3


def test_drift_failed_and_uncovered_without_baseline(root):
    inv = sysmap.collect_inventory(root, fake_run)
    findings = sysmap.find_drift(inv, REGISTRY, previous=None)
    keys = {f.key for f in findings}
    assert "drift:failed:clio-uap-harvest.service" in keys          # failed larmar direkt
    assert "drift:uncovered:mystery-1" in keys                      # obevakad container
    assert "drift:uncovered:qdrant" not in keys                     # täckt via containers: [...]
    assert "drift:uncovered:qdrant_old_20261026" not in keys        # stoppad -> aldrig obevakad
    assert not any(k.startswith("drift:new") for k in keys)         # ingen baslinje = inga "ny"-fynd
    failed = next(f for f in findings if "failed" in f.key)
    assert failed.remind_days == 3 and failed.rank == 0


def test_drift_new_and_down_against_baseline(root):
    inv = sysmap.collect_inventory(root, fake_run)
    previous = {"containers": {"qdrant": "up", "pwpush": "up", "gone-1": "up", "odoo19-odoo-1": "down"},
                "units": {"clio-vigil.service": "inactive"}}
    keys = {f.key.rsplit(":", 1)[0] if f.key.startswith("drift:down") else f.key
            for f in sysmap.find_drift(inv, REGISTRY, previous)}
    assert "drift:new:odoo19-db-1" in keys and "drift:new:mystery-1" in keys
    assert "drift:new:ollama.service" in keys and "drift:new:clio-versionwatch.timer" in keys
    assert "drift:down:gone-1" in keys
    assert "drift:new:odoo19-odoo-1" not in keys                    # fanns redan i baslinjen (var nere)


def test_ignore_list_suppresses_new_uncovered_and_down(root):
    inv = sysmap.collect_inventory(root, fake_run)
    registry = {**REGISTRY, "systemkarta": {"ignore": ["mystery-1", "gone-1"]}}
    keys = {f.key for f in sysmap.find_drift(inv, registry, {"containers": {"gone-1": "up"}, "units": {}})}
    assert "drift:uncovered:mystery-1" not in keys and not any("gone-1" in k for k in keys)
    assert "drift:new:mystery-1" not in keys


def test_diagram_has_stacks_timers_edges_and_failed_class(root):
    inv = sysmap.collect_inventory(root, fake_run)
    topology = {"external": {"Mail": "Mail (IMAP/SMTP)"},
                "edges": [{"from": "odoo19-odoo-1", "to": "odoo19-db-1", "label": "databas"},
                          {"from": "clio-versionwatch.service", "to": "Mail"},
                          {"from": "odoo19-odoo-1", "to": "finns-inte", "label": "x"},
                          {"from": "ollama.service", "to": "qdrant", "verified": False}]}
    diagram = sysmap.build_diagram(inv, topology)
    assert diagram.startswith("flowchart LR") and 'subgraph p_odoo19["odoo19"]' in diagram
    assert 'qdrant["qdrant<br/>v1.21.0"]' in diagram and "qdrant_old" not in diagram    # stoppade ritas inte
    assert "odoo19_odoo_1 -->|databas| odoo19_db_1" in diagram
    assert "clio_versionwatch_service --> ext_Mail" in diagram
    assert "ollama_service -.-> qdrant" in diagram                                         # overifierat = streckat
    assert "finns-inte" not in diagram and "finns_inte" not in diagram                     # okänd ände hoppas över
    assert "clio_versionwatch_timer --> clio_versionwatch_service" in diagram
    assert "class clio_uap_harvest_service failed" in diagram


def test_render_markdown_sections(root):
    inv = sysmap.collect_inventory(root, fake_run)
    findings = sysmap.find_drift(inv, REGISTRY, None)
    md = sysmap.render(inv, REGISTRY, {}, findings, datetime(2026, 12, 22, 21, 0), "abc1234")
    for heading in ("# Systemkarta", "## Avvikelser just nu", "```mermaid", "## Containrar som körs",
                    "## Stoppade containrar", "## Egna tjänster (systemd)", "## Timers", "## Cron (clioadmin)",
                    "## Diskar", "## Moduler i repot (3)"):
        assert heading in md, heading
    assert "repo abc1234" in md and "| mystery-1 |" in md and "**nej**" in md      # obevakad container markeras
    assert "RAG" in md and "failed/failed ⚠" in md and "2026-12-23 06:45" in md
    assert "Avstängda rader:" in md


def test_check_all_writes_file_and_updates_state(root, tmp_path):
    out = tmp_path / "out" / "SYSTEMKARTA.md"
    registry = {**REGISTRY, "systemkarta": {"out": str(out), "ignore": []}}
    state: dict = {}
    findings, summary = sysmap.check_all(registry, date(2026, 12, 22), state, run=fake_run, root=root,
                                         now=datetime(2026, 12, 22, 21, 0))
    assert out.exists() and out.read_text(encoding="utf-8").startswith("# Systemkarta")
    assert state["inventory"]["containers"]["qdrant"] == "up" and state["inventory"]["units"]["ollama.service"] == "active"
    assert summary == "5 containrar uppe, 1 timers, 1 enheter failed" and findings


def test_check_all_is_off_without_registry_section(root):
    assert sysmap.check_all({"services": []}, date(2026, 12, 22), {}, run=lambda *a, **k: 1 / 0, root=root) == ([], "")


def test_collect_wires_sysmap_into_overview_and_skips_with_only():
    registry = {"systemkarta": {}}
    findings, overview = vwatch.collect(registry, date(2026, 12, 22),
                                        sysmap_check=lambda reg, today, state: ([], "12 containrar uppe"))
    assert any("Systemkarta" in line and "12 containrar" in line for line in overview)
    _, overview = vwatch.collect(registry, date(2026, 12, 22), only="x", sysmap_check=lambda *a: 1 / 0)
    assert overview == []


def test_real_registry_and_topology_are_consistent():
    import yaml
    base = Path(__file__).resolve().parent.parent
    registry = yaml.safe_load((base / "registry.yaml").read_text(encoding="utf-8"))
    topology = yaml.safe_load((base / "topology.yaml").read_text(encoding="utf-8"))
    assert "systemkarta" in registry
    covered = sysmap.covered_containers(registry)
    assert {"qdrant", "rocketchat-rocketchat-1", "odoo19-odoo-1", "pwpush"} <= covered
    for edge in topology["edges"]:
        assert {"from", "to"} <= set(edge)
        assert edge["to"] in topology["external"] or "." in edge["to"] or "-" in edge["to"] or edge["to"] == "qdrant"
