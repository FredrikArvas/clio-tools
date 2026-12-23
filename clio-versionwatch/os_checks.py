"""
os_checks.py — operativsystemet på EliteDesk (Ubuntu), kärna och NVIDIA-drivrutin.

    os_eol      Ubuntu-releasen närmar sig supportslut (endoflife.date)
    os_apt      väntande apt-uppdateringar (säkerhet bevakas hårdare)
    os_reboot   omstart krävs (kärna/bibliotek uppdaterat)
    os_driver   nyare NVIDIA-drivrutin finns för kortet (enligt `ubuntu-drivers devices`, alltså
                bara drivrutiner som stödjer GPU:n — 590+ saknar Pascal och föreslås därför aldrig)

Allt går via injicerbart `run`; ingenting ändras på servern.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from datetime import date
from pathlib import Path
from typing import Callable

from probes import ProbeError, run_command
from versions import Finding

EOL_WARN_DAYS = 180
SHOW_PKGS = 12


def _safe(run: Callable, cmd: list[str], timeout: int = 60) -> str | None:
    try:
        return run(cmd, timeout=timeout)
    except (ProbeError, OSError):
        return None


def _check_release(today: date, run: Callable, findings: list[Finding], overview: list[str]) -> None:
    release = (_safe(run, ["lsb_release", "-rs"]) or "").strip()
    if not release:
        return
    desc = (_safe(run, ["lsb_release", "-ds"]) or "").strip()
    raw = _safe(run, ["curl", "-s", "-m", "20", f"https://endoflife.date/api/ubuntu/{release}.json"], 40)
    note = "EOL okänt"
    try:
        eol = date.fromisoformat(json.loads(raw)["eol"])
        days = (eol - today).days
        note = f"support till {eol.isoformat()}"
        if days <= EOL_WARN_DAYS:
            state = "har passerat" if days < 0 else f"om {days} dagar"
            findings.append(Finding("os_eol", "Ubuntu", f"os_eol:{release}:{eol.isoformat()}",
                                    f"Ubuntu {release}: supportslut {eol.isoformat()} ({state})",
                                    running=release, remind_days=30))
    except (TypeError, ValueError, KeyError):
        pass
    overview.append(f"  {'Ubuntu':<26}{release:<16}{note} ({desc})")


def _check_apt(run: Callable, findings: list[Finding], overview: list[str]) -> None:
    out = _safe(run, ["sh", "-c", "apt list --upgradable 2>/dev/null"], 120)
    if out is None:
        return
    pkgs = [line for line in out.splitlines() if "/" in line and "[" in line]
    names = sorted(line.split("/")[0] for line in pkgs)
    n_sec = sum(1 for line in pkgs if "-security" in line.split()[0])
    if pkgs:
        digest = hashlib.sha1(",".join(names).encode()).hexdigest()[:8]
        shown = ", ".join(names[:SHOW_PKGS]) + (f" (+{len(names) - SHOW_PKGS} till)" if len(names) > SHOW_PKGS else "")
        findings.append(Finding(
            "os_apt", "Ubuntu", f"os_apt:{digest}:{n_sec}",
            f"Ubuntu: {len(pkgs)} paket väntar på uppdatering (varav {n_sec} säkerhet)",
            detail=shown, remind_days=3 if n_sec else 7, rank=0 if n_sec else 5))
    overview.append(f"  {'Ubuntu apt':<26}{str(len(pkgs)) + ' väntar':<16}{n_sec} säkerhet")


def _check_reboot(run: Callable, findings: list[Finding], overview: list[str]) -> None:
    kernel = (_safe(run, ["uname", "-r"]) or "").strip()
    out = _safe(run, ["sh", "-c",
                      "if [ -f /var/run/reboot-required ]; then echo NEEDED; "
                      "cat /var/run/reboot-required.pkgs 2>/dev/null; fi"]) or ""
    if "NEEDED" in out:
        pk = ", ".join(sorted({p for p in out.split() if p != "NEEDED"})) or "okänt"
        findings.append(Finding("os_reboot", "Ubuntu", f"os_reboot:{kernel}",
                                f"Ubuntu: omstart krävs (kärna {kernel})", detail=pk, remind_days=3, rank=1))
        overview.append(f"  {'Ubuntu kärna':<26}{kernel + " ":<16}OMSTART KRÄVS")
    else:
        overview.append(f"  {'Ubuntu kärna':<26}{kernel + " ":<16}ingen omstart krävs")


def _check_nvidia(cfg: dict, run: Callable, findings: list[Finding], overview: list[str]) -> None:
    smi = _safe(run, ["nvidia-smi", "--query-gpu=driver_version,name", "--format=csv,noheader"])
    if not smi:
        return
    version, _, gpu = smi.strip().partition(",")
    version, gpu = version.strip(), gpu.strip()
    major = int(version.split(".")[0])
    devices = _safe(run, ["sh", "-c", "ubuntu-drivers devices 2>/dev/null"], 120) or ""
    majors = {int(m) for m in re.findall(r"driver\s*:\s*nvidia-driver-(\d+)(?:\s|$)", devices)}
    best = max(majors) if majors else None
    note = f"{gpu}; senaste som stödjer kortet: {best}" if best else gpu
    if best and best > major:
        need = cfg.get("nvidia_min_driver")
        why = ""
        if need and major < need:
            why = f"Ollamas CUDA kräver ≥{need}; Ollama kör nu Vulkan och behöver omstartskontrollen efter boot."
        findings.append(Finding(
            "os_driver", "NVIDIA", f"os_driver:{version}:{best}",
            f"NVIDIA-drivrutin {version} → nvidia-driver-{best} finns för {gpu}",
            running=version, latest=str(best), detail=why, remind_days=30, rank=2))
    overview.append(f"  {'NVIDIA-drivrutin':<26}{version:<16}{note}")


CORE_DIR = Path(__file__).resolve().parent.parent / "clio-core"
SECRETS_LIST = CORE_DIR / "secrets.list"


def _check_sealed(findings: list[Finding], overview: list[str], list_path: Path | None = None) -> None:
    """Servern är 'förseglad' när hemligheter i tmpfs (clio_core.vault) saknas efter omstart/strömavbrott.
    Utan secrets.list (t.ex. på annan dator) görs ingen kontroll."""
    list_path = list_path or SECRETS_LIST
    if not list_path.is_file():
        return
    sys.path.insert(0, str(CORE_DIR))
    try:
        from clio_core import vault
        names = vault.read_secret_list(list_path)
        missing = vault.missing_secrets(names)
    finally:
        sys.path.pop(0)
    if missing:
        findings.append(Finding(
            "os_sealed", "Hemligheter", f"os_sealed:{','.join(sorted(missing))}",
            f"Servern är förseglad: {len(missing)} av {len(names)} hemligheter saknas",
            detail=", ".join(missing) + " — kör clio-unseal.ps1 från din dator (värdena finns i RoboForm). "
                   "Tills dess kör de schemalagda jobben som behöver dem inte.",
            remind_days=1, rank=0))
        overview.append(f"  {'Hemligheter (tmpfs)':<26}{'FÖRSEGLAD':<16}saknas: {', '.join(missing)}")
    else:
        overview.append(f"  {'Hemligheter (tmpfs)':<26}{'upplåst':<16}alla {len(names)} finns")


def check_os(cfg: dict | None, today: date, run: Callable = run_command) -> tuple[list[Finding], list[str]]:
    cfg = cfg or {}
    findings: list[Finding] = []
    overview: list[str] = []
    _check_release(today, run, findings, overview)
    _check_apt(run, findings, overview)
    _check_reboot(run, findings, overview)
    _check_nvidia(cfg, run, findings, overview)
    _check_sealed(findings, overview)
    return findings, overview
