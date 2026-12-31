"""Tester för isoleringskontrollen. Ingen Docker behövs."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import check_isolation as isolation  # noqa: E402


def _container(name, service, project=isolation.PROJECT, networks=None, ports=None, exposed=None):
    networks = networks or {isolation.INTERNAL_NETWORK: "10.0.0.2"}
    return {
        "Name": f"/{name}",
        "Config": {"Labels": {"com.docker.compose.project": project, "com.docker.compose.service": service},
                   "ExposedPorts": {key: {} for key in (exposed or [])}},
        "NetworkSettings": {"Networks": {key: {"IPAddress": value} for key, value in networks.items()},
                            "Ports": ports or {}},
    }


def test_listening_ports_from_ss():
    text = ("LISTEN 0 4096 0.0.0.0:22 0.0.0.0:*\n"
            "LISTEN 0 4096 [::]:445 [::]:*\n"
            "LISTEN 0 4096 127.0.0.53%lo:53 0.0.0.0:*\n")
    assert isolation.parse_listening_ports(text) == [22, 53, 445]


def test_only_global_addresses():
    interfaces = [{"addr_info": [{"local": "127.0.0.1", "scope": "host"}]},
                  {"addr_info": [{"local": "10.1.1.1", "scope": "global"},
                                 {"local": "fe80::1", "scope": "link"}]}]
    assert isolation.parse_host_addresses(interfaces) == ["10.1.1.1"]


def test_production_containers_are_forbidden_targets():
    prod = _container("odoo19-db-1", "db", project="odoo19", networks={"odoo19_default": "10.9.0.3"},
                      exposed=["5432/tcp"])
    own = _container("odoo19-test-db-1", "db", exposed=["5432/tcp"])
    targets = isolation.forbidden_targets("10.0.0.1", ["10.1.1.1"], [22], [prod, own])
    assert ("10.9.0.3", 5432) in targets
    assert ("10.0.0.2", 5432) not in targets
    assert ("10.0.0.1", 22) in targets and ("10.1.1.1", 22) in targets
    assert ("1.1.1.1", 443) in targets


def test_own_container_on_first_address_is_not_a_leak():
    graph = _container("odoo19-test-neo4j-family-1", "neo4j-family",
                       networks={isolation.INTERNAL_NETWORK: "10.0.0.1"})
    targets = isolation.forbidden_targets("10.0.0.1", ["10.1.1.1"], [7687], [graph])
    assert ("10.0.0.1", 7687) not in targets
    assert ("10.1.1.1", 7687) in targets


def test_evaluate_reports_leak():
    reached = [["db", 5432], ["neo4j-family", 7687], ["10.0.0.1", 22]]
    leaks, missing = isolation.evaluate(reached, [("10.0.0.1", 22), ("10.0.0.1", 80)])
    assert leaks == [("10.0.0.1", 22)]
    assert missing == []


def test_evaluate_reports_missing_own_service():
    leaks, missing = isolation.evaluate([["db", 5432]], [("10.0.0.1", 22)])
    assert leaks == []
    assert missing == [("neo4j-family", 7687)]


def test_correct_structure_has_no_problems():
    proxy = _container("odoo19-test-proxy-1", "proxy",
                       networks={isolation.INTERNAL_NETWORK: "10.0.0.5", "odoo19-test_front": "10.2.0.2"},
                       ports={"80/tcp": [{"HostIp": "100.64.0.1", "HostPort": "8179"}]})
    odoo = _container("odoo19-test-odoo-1", "odoo", ports={"8069/tcp": None})
    assert isolation.structure_problems([proxy, odoo]) == []


@pytest.mark.parametrize("container", [
    _container("odoo19-test-odoo-1", "odoo",
               networks={isolation.INTERNAL_NETWORK: "10.0.0.2", "odoo19_default": "10.9.0.9"}),
    _container("odoo19-test-db-1", "db", ports={"5432/tcp": [{"HostIp": "100.64.0.1"}]}),
    _container("odoo19-test-proxy-1", "proxy", ports={"80/tcp": [{"HostIp": "0.0.0.0"}]}),
])
def test_structure_problem_is_found(container):
    assert len(isolation.structure_problems([container])) == 1


def test_stopped_test_environment_is_not_reported_as_isolated(monkeypatch):
    monkeypatch.setattr(isolation, "_containers", lambda: [])
    assert isolation.main() == 2
