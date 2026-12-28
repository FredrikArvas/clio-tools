"""
winget_receive.py <dator> — tar emot en dators winget-rapport på stdin (base64 av JSON).

Körs som tvingat kommando för datorns SSH-nyckel i authorized_keys, så att nyckeln inte ger
något annat på servern och datornamnet bestäms av servern, inte av avsändaren. All indata valideras.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import sys
from datetime import datetime
from pathlib import Path

import winget_checks

MAX_BYTES = 512 * 1024
MAX_FIELD = 200
_HOST = re.compile(r"^[a-z0-9_-]{1,40}$")


def decode(raw: bytes) -> str:
    """Utskriften från winget ur meddelandet. ValueError vid fel format eller misslyckad körning."""
    if len(raw) > MAX_BYTES:
        raise ValueError("rapporten är för stor")
    text = raw.decode("utf-8-sig", errors="replace")
    try:
        message = json.loads(base64.b64decode("".join(text.split()), validate=True).decode("utf-8-sig"))
        exit_code, output = message["exit_code"], message["output"]
    except (binascii.Error, KeyError, TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"oläsbar rapport: {exc}") from exc
    if exit_code != 0 or not isinstance(output, str) or not output.strip():
        raise ValueError(f"winget misslyckades på datorn (exit {exit_code})")
    return output


def store(host: str, raw: bytes, now: datetime, data_dir: Path = winget_checks.DATA_DIR) -> int:
    """Sparar rapporten atomiskt och returnerar antalet program att uppdatera."""
    if not _HOST.match(host):
        raise ValueError("ogiltigt datornamn")
    packages = [{key: value[:MAX_FIELD] for key, value in package.items()}
                for package in winget_checks.parse_upgrades(decode(raw))]
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / f"{host}.json"
    tmp = path.with_suffix(".tmp")
    report = {"host": host, "received": now.isoformat(timespec="seconds"), "packages": packages}
    tmp.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    return len(packages)


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("användning: winget_receive.py <dator>", file=sys.stderr)
        return 2
    try:
        count = store(argv[0], sys.stdin.buffer.read(MAX_BYTES + 1), datetime.now())
    except (ValueError, OSError) as exc:
        print(f"FEL: {exc}", file=sys.stderr)
        return 1
    print(f"OK: {count} program att uppdatera")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
