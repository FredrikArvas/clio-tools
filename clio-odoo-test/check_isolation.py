"""
check_isolation.py
Kontrollerar att testmiljön inte når produktion, servern eller internet. Körs på servern.

Usage:
    python3 check_isolation.py

Målen läses av vid körningen: serverns adresser och lyssnande portar, övriga containrar
och testnätets gateway. Inget skrivs eller ändras. Endast TCP kontrolleras.

Slutkod: 0 = isolerad, 1 = läcka, 2 = kontrollen gick inte att genomföra.
"""

import ipaddress
import json
import logging
import subprocess
import sys

PROJECT = "odoo19-test"
PROBE_CONTAINER = f"{PROJECT}-odoo-1"
INTERNAL_NETWORK = f"{PROJECT}_intern"
PROXY_SERVICE = "proxy"
MUST_REACH = [("db", 5432), ("neo4j-family", 7687)]
# Publika DNS-servrar och webbadresser: svarar någon av dem har testet en väg ut.
INTERNET_TARGETS = [("1.1.1.1", 443), ("1.1.1.1", 53), ("8.8.8.8", 443), ("8.8.8.8", 53)]
DNS_NAME = "github.com"
WILDCARD_ADDRESSES = ("", "0.0.0.0", "::")
COMMAND_TIMEOUT = 60
PROBE_TIMEOUT = 600

# Körs inne i testcontainern. Läser målen på stdin och svarar med dem som gick att nå.
PROBE_CODE = """
import json, socket, sys
from concurrent.futures import ThreadPoolExecutor

def is_open(target):
    try:
        with socket.create_connection((target[0], target[1]), timeout=2):
            return True
    except OSError:
        return False

request = json.load(sys.stdin)
with ThreadPoolExecutor(32) as pool:
    results = list(pool.map(is_open, request["targets"]))
try:
    socket.getaddrinfo(request["dns_name"], 443)
    has_dns = True
except OSError:
    has_dns = False
print(json.dumps({"open": [t for t, ok in zip(request["targets"], results) if ok], "has_dns": has_dns}))
"""

logger = logging.getLogger("clio-odoo-test")


class CheckError(Exception):
    """Kontrollen gick inte att genomföra."""


def _run(command: list, stdin: str = None, timeout: int = COMMAND_TIMEOUT) -> str:
    result = subprocess.run(command, input=stdin, capture_output=True, text=True,
                            encoding="utf-8", timeout=timeout)
    if result.returncode != 0:
        lines = result.stderr.strip().splitlines()
        raise CheckError(f"{' '.join(command[:3])}: {lines[-1] if lines else 'fel'}")
    return result.stdout


def parse_host_addresses(interfaces: list) -> list:
    """Serverns globala adresser ur `ip -j addr`."""
    return sorted({info["local"] for interface in interfaces
                   for info in interface.get("addr_info", [])
                   if info.get("scope") == "global" and "local" in info})


def parse_listening_ports(text: str) -> list:
    """Portar ur `ss -ltnH`."""
    ports = set()
    for line in text.splitlines():
        columns = line.split()
        if len(columns) >= 4:
            ports.add(int(columns[3].rsplit(":", 1)[1]))
    return sorted(ports)


def is_test_container(container: dict) -> bool:
    labels = container["Config"].get("Labels") or {}
    return labels.get("com.docker.compose.project") == PROJECT


def other_container_targets(containers: list) -> list:
    """(adress, port) för containrar utanför testet, produktionen inräknad."""
    targets = []
    for container in containers:
        if is_test_container(container):
            continue
        ports = [int(key.split("/")[0]) for key in (container["Config"].get("ExposedPorts") or {})
                 if key.endswith("/tcp")]
        for network in container["NetworkSettings"]["Networks"].values():
            if network.get("IPAddress"):
                targets.extend((network["IPAddress"], port) for port in ports)
    return targets


def test_addresses(containers: list) -> set:
    """Testets egna adresser. I ett isolerat nät kan en container få nätets .1."""
    return {network["IPAddress"] for container in filter(is_test_container, containers)
            for network in container["NetworkSettings"]["Networks"].values()}


def structure_problems(containers: list) -> list:
    """Fel i hur testets containrar är inkopplade: nät och publicerade portar."""
    problems = []
    for container in filter(is_test_container, containers):
        name = container["Name"].lstrip("/")
        service = container["Config"]["Labels"].get("com.docker.compose.service")
        networks = set(container["NetworkSettings"]["Networks"])
        published = [binding for bindings in (container["NetworkSettings"].get("Ports") or {}).values()
                     for binding in (bindings or [])]
        if service != PROXY_SERVICE:
            if networks != {INTERNAL_NETWORK}:
                problems.append(f"{name} ligger på {sorted(networks)}, ska bara ligga på {INTERNAL_NETWORK}")
            if published:
                problems.append(f"{name} publicerar en port, det ska bara {PROXY_SERVICE} göra")
        elif any(binding.get("HostIp", "") in WILDCARD_ADDRESSES for binding in published):
            problems.append(f"{name} publicerar på alla nätverkskort")
    return problems


def forbidden_targets(gateway: str, addresses: list, ports: list, containers: list) -> list:
    """Allt som testet inte får nå."""
    targets = [(address, port) for address in [gateway, *addresses] for port in ports]
    targets.extend(other_container_targets(containers))
    targets.extend(INTERNET_TARGETS)
    own = test_addresses(containers)
    return sorted({target for target in targets if target[0] not in own})


def evaluate(open_targets: list, forbidden: list) -> tuple:
    """(läckor, mål som borde nås men inte gör det)."""
    reached = {(host, port) for host, port in open_targets}
    leaks = sorted(reached & set(forbidden))
    missing = [target for target in MUST_REACH if target not in reached]
    return leaks, missing


def _gateway() -> str:
    network = json.loads(_run(["docker", "network", "inspect", INTERNAL_NETWORK]))[0]
    subnet = ipaddress.ip_network(network["IPAM"]["Config"][0]["Subnet"])
    return str(subnet.network_address + 1)


def _containers() -> list:
    identifiers = _run(["docker", "ps", "-q"]).split()
    return json.loads(_run(["docker", "inspect", *identifiers])) if identifiers else []


def _probe(targets: list) -> dict:
    request = json.dumps({"targets": targets, "dns_name": DNS_NAME})
    command = ["docker", "exec", "-i", PROBE_CONTAINER, "python3", "-c", PROBE_CODE]
    return json.loads(_run(command, stdin=request, timeout=PROBE_TIMEOUT))


def check() -> int:
    containers = _containers()
    if not any(map(is_test_container, containers)):
        raise CheckError("testmiljön körs inte")
    addresses = parse_host_addresses(json.loads(_run(["ip", "-j", "addr"])))
    ports = parse_listening_ports(_run(["ss", "-ltnH"]))
    if not addresses or not ports:
        raise CheckError("hittar inga adresser eller portar att prova")
    forbidden = forbidden_targets(_gateway(), addresses, ports, containers)
    answer = _probe(MUST_REACH + forbidden)
    leaks, missing = evaluate(answer["open"], forbidden)
    problems = structure_problems(containers)

    print(f"Provade {len(forbidden)} förbjudna mål ({len(addresses)} serveradresser, {len(ports)} portar).")
    if answer["has_dns"]:
        print(f"OBS: namn som {DNS_NAME} går att slå upp från testet. Anslutning prövas separat.")
    for host, port in leaks:
        print(f"LÄCKA: {host}:{port} nås från testet")
    for problem in problems:
        print(f"LÄCKA: {problem}")
    if leaks or problems:
        return 1
    if missing:
        raise CheckError(f"testet når inte sina egna tjänster {missing}, så resultatet bevisar inget")
    print("Isolerad: inget förbjudet mål gick att nå.")
    return 0


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        return check()
    except (CheckError, OSError, KeyError, ValueError, subprocess.TimeoutExpired) as error:
        logger.error("Kontrollen gick inte att genomföra: %s", error)
        return 2


if __name__ == "__main__":
    sys.exit(main())
