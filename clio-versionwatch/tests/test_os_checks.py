"""Tester för os_checks.py — ingen server, inget nätverk."""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import os_checks  # noqa: E402

TODAY = date(2026, 12, 22)

APT = ("Listing...\n"
       "docker-ce/noble 5:29.10.2 amd64 [upgradable from: 5:29.10.1]\n"
       "openssl/noble-security 3.0.13 amd64 [upgradable from: 3.0.12]\n")
DEVICES = ("driver   : nvidia-driver-555 - third-party non-free recommended\n"
           "driver   : nvidia-driver-580 - third-party non-free\n"
           "driver   : nvidia-driver-580-server - distro non-free\n")


def fake_run(reboot: bool = False, apt: str = APT, driver: str = "555.42.06, NVIDIA GeForce GTX 1050 Ti"):
    def run(cmd, timeout=60):
        joined = " ".join(cmd)
        if "lsb_release -rs" in joined:
            return "24.04\n"
        if "lsb_release -ds" in joined:
            return "Ubuntu 24.04.5 LTS\n"
        if "endoflife.date" in joined:
            return '{"eol": "2029-05-31"}'
        if "apt list" in joined:
            return apt
        if "uname" in joined:
            return "6.8.0-155-generic\n"
        if "reboot-required" in joined:
            return "NEEDED\nlinux-base\n" if reboot else ""
        if "nvidia-smi" in joined:
            return driver
        if "ubuntu-drivers" in joined:
            return DEVICES
        raise AssertionError(joined)
    return run


def kinds(findings):
    return sorted(f.kind for f in findings)


def test_apt_and_driver_findings():
    findings, overview = os_checks.check_os({"nvidia_min_driver": 570}, TODAY, run=fake_run())
    assert kinds(findings) == ["os_apt", "os_driver"]
    apt = next(f for f in findings if f.kind == "os_apt")
    assert "2 paket" in apt.title and "1 säkerhet" in apt.title and apt.remind_days == 3
    driver = next(f for f in findings if f.kind == "os_driver")
    assert driver.latest == "580" and "570" in driver.detail      # 580-server och 590+ räknas inte som förslag fel
    assert any("24.04" in row for row in overview)


def test_reboot_required():
    findings, _ = os_checks.check_os({}, TODAY, run=fake_run(reboot=True))
    reboot = next(f for f in findings if f.kind == "os_reboot")
    assert "linux-base" in reboot.detail


def test_clean_system_has_no_findings():
    findings, overview = os_checks.check_os({}, TODAY, run=fake_run(apt="Listing...\n", driver="580.1, GPU"))
    assert findings == []
    assert any("ingen omstart" in row for row in overview)


def test_eol_warning_inside_window():
    def run(cmd, timeout=60):
        if "endoflife.date" in " ".join(cmd):
            return '{"eol": "2027-03-01"}'
        return fake_run()(cmd, timeout)
    findings, _ = os_checks.check_os({}, TODAY, run=run)
    assert "os_eol" in kinds(findings)
