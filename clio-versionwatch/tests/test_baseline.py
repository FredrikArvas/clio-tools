"""Larmen mot baslinjen."""

import os
from datetime import datetime, timedelta

import baseline
import ledger
from probes import ProbeError

NOW = datetime(2027, 1, 2, 7, 30)

BASELINE = """# Baslinje
## Containrar
| Namn | Syfte | Klass |
|---|---|---|
| odoo | Odoo | prod |
| rocketchat-* | chatt | test |
## Tjänster (systemd)
| Namn | Klass |
|---|---|
| nginx | prod |
| clio-recruit | prod |
## Cron
| Namn | Klass |
|---|---|
| odoo_backup.sh | prod |
## Odoo-databaser (odoo19-db-1)
| Namn | Klass |
|---|---|
| aiab | prod |
| *_t1 | test |
## Odoo 18-databaser (odoo-db-1)
| Namn | Klass |
|---|---|
| ssf | avveckla |
## Qdrant-samlingar
| Namn | Klass |
|---|---|
| vigil_* | prod |
| mem_ssf, cap_ssf_* | avveckla |
"""


def _server(containers="odoo|img|Up 2 days|||| ", databases="aiab\naiab_t1\n", nginx="active"):
    def run(cmd):
        if cmd[:2] == ["docker", "ps"]:
            return containers
        if cmd[:2] == ["docker", "exec"]:
            return databases
        if cmd[:2] == ["systemctl", "show"]:
            if "--property=Id,LoadState,ActiveState" not in cmd:
                return ""
            return (f"Id=nginx.service\nLoadState=loaded\nActiveState={nginx}\n\n"
                    "Id=clio-recruit.service\nLoadState=loaded\nActiveState=inactive\n\n"
                    "Id=clio-recruit.timer\nLoadState=loaded\nActiveState=active\n")
        if cmd[0] == "crontab":
            return "0 2 * * * /home/x/odoo_backup.sh >> log\n"
        return ""
    return run


def _check(tmp_path, run=None, age_hours=5, collections=("vigil_news",)):
    (tmp_path / "base.md").write_text(BASELINE, encoding="utf-8")
    for name in ("postgres/d/aiab.sql.gz", "server/elitedeskgpu-config-1.tar.gz", "neo4j/d/graf.dump", "backup.log"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")
        stamp = (NOW - timedelta(hours=age_hours)).timestamp()
        os.utime(path, (stamp, stamp))
    registry = {"baslinje": {"file": str(tmp_path / "base.md"), "backup_root": str(tmp_path),
                             "db_container": "db", "neo4j_containers": ["graf"], "qdrant_url": "u", "disk_max_percent": 85}}
    found, _ = baseline.check_all(registry, run=run or _server(), fetch=lambda url: list(collections),
                                  now=NOW, unit_dir=tmp_path / "units")
    return {f.key: f for f in found}


def test_matching_server_gives_no_findings(tmp_path):
    assert _check(tmp_path) == {}


def test_stopped_prod_container_and_service_are_alarms(tmp_path):
    found = _check(tmp_path, _server("odoo|img|Exited (1)|||| ", nginx="failed"))
    assert found["baslinje:container-nere:odoo"].rank == baseline.HIGH
    assert "baslinje:tjanst-nere:nginx" in found


def test_unlisted_things_are_reported_but_listed_test_containers_are_not(tmp_path):
    containers = "odoo|i|Up|||| \nrocketchat-db|i|Exited|||| \nnytt|i|Up|||| "
    found = _check(tmp_path, _server(containers, "aiab\nskrap\n"), collections=("vigil_a", "okand"))
    assert set(found) == {"baslinje:container-okand:nytt", "baslinje:databas-okand:skrap",
                          "baslinje:qdrant-okand:okand"}


def test_old_backups_are_alarms(tmp_path):
    found = _check(tmp_path, age_hours=50)
    assert set(found) == {"baslinje:backup:aiab", "baslinje:backup:konfiguration", "baslinje:backup:graf"}


def test_unreadable_source_keeps_ledger_items_open(tmp_path):
    ok = _server()

    def run(cmd):
        if cmd[:2] == ["docker", "ps"]:
            raise ProbeError("docker nere")
        return ok(cmd)

    found = _check(tmp_path, run)
    assert "baslinje:fel:docker" in found
    assert not any(key.startswith("baslinje:container") for key in found)
    assert "baslinje" not in ledger.checked_scopes({}, list(found.values()), [], set(), [])


def test_failed_night_run_is_an_alarm(tmp_path):
    log = tmp_path / "backup.log"
    log.write_text("[x] === Backup klar ===\n[y] === Backup klar, men filestore MISSLYCKADES ===\n", encoding="utf-8")
    assert [f.key for f in baseline.check_backup_log(log)] == ["baslinje:backup:nattkorningen"]


def test_missing_baseline_file_is_an_alarm(tmp_path):
    found, _ = baseline.check_all({"baslinje": {"file": str(tmp_path / "saknas.md")}})
    assert [f.key for f in found] == ["baslinje:fel:fil"]
