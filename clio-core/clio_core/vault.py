"""
vault.py — hemligheter som bara finns i serverns minne (tmpfs), aldrig på disk.

Modell ("förseglad server"):
  * Huvudposten ligger i Fredriks lösenordsvalv (RoboForm).
  * Efter omstart/strömavbrott kör Fredrik `clio-unseal.ps1` från sin dator. Det skickar
    varje hemlighet över SSH (stdin) till /run/clio-secrets/<namn> (tmpfs, 0600).
  * Tjänsterna läser med get_secret(namn). Saknas hemligheten är servern förseglad och
    anropet stoppar med ett tydligt fel — det finns ingen fallback till .env eller miljö.

Hemligheter får aldrig skrivas till logg, felmeddelanden eller disk. Här läses värdet
bara, och felmeddelanden innehåller aldrig värdet.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

DEFAULT_DIR = "/run/clio-secrets"
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class SealedError(RuntimeError):
    """Hemligheten saknas: servern är förseglad (eller namnet är fel)."""


def secrets_dir() -> Path:
    # Systemd LoadCredential= sätter CREDENTIALS_DIRECTORY; annars gemensam tmpfs-katalog.
    return Path(os.environ.get("CLIO_SECRETS_DIR") or DEFAULT_DIR)


def _path(name: str) -> Path:
    if not _NAME.match(name):
        raise ValueError(f"Ogiltigt hemlighetsnamn: {name!r}")
    return secrets_dir() / name


def _clean(text: str) -> str:
    """Ta bort BOM (U+FEFF) och avslutande radbrytning: transport via PowerShell/SSH kan lägga till dem."""
    return text.lstrip("\ufeff").rstrip("\r\n")


def has_secret(name: str) -> bool:
    try:
        return bool(_clean(_path(name).read_text(encoding="utf-8")))
    except FileNotFoundError:
        return False


def get_secret(name: str) -> str:
    """Värdet för `name`. Stoppar med SealedError om servern är förseglad."""
    p = _path(name)
    try:
        value = _clean(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        value = ""
    if not value:
        raise SealedError(
            f"Servern är förseglad: hemligheten '{name}' saknas i {secrets_dir()}. "
            f"Kör clio-unseal.ps1 från din dator (värdet finns i lösenordsvalvet)."
        )
    return value


def missing_secrets(names: list[str]) -> list[str]:
    """Namn ur `names` som inte finns (för bevakning/larm)."""
    return [n for n in names if not has_secret(n)]


def read_secret_list(path: Path) -> list[str]:
    """Läs secrets.list: ett namn per rad, '#' inleder kommentar."""
    names: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            names.append(line.split()[0])
    return names
