"""
state.py — minns vad som redan rapporterats, så att samma sak inte mailas varje dygn.

En Finding har en `key` (t.ex. 'update:Qdrant:v1.21.0'). Den rapporteras när nyckeln är ny,
och påminns om efter `remind_days` dagar så länge den inte åtgärdats.
Nycklar som inte längre uppstår (tjänsten uppdaterad) rensas bort.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path

DEFAULT_STATE = Path.home() / "logs" / "versionwatch_state.json"


def state_path() -> Path:
    return Path(os.environ.get("VWATCH_STATE", str(DEFAULT_STATE)))


def load(path: Path | None = None) -> dict:
    path = path or state_path()
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"reported": {}}
    return {"reported": {}}


def save(state: dict, path: Path | None = None) -> None:
    path = path or state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def is_due(state: dict, key: str, remind_days: int, now: datetime) -> bool:
    last = state.get("reported", {}).get(key)
    if not last:
        return True
    try:
        return now - datetime.fromisoformat(last) >= timedelta(days=remind_days)
    except ValueError:
        return True


def mark_reported(state: dict, keys: list[str], now: datetime) -> None:
    reported = state.setdefault("reported", {})
    for key in keys:
        reported[key] = now.isoformat(timespec="seconds")


def bump_failures(state: dict, failing_keys: set[str]) -> dict[str, int]:
    """Räknar i rad misslyckade kontroller per nyckel; nollställer de som lyckats. Ger nuvarande räknare."""
    counts = state.setdefault("failures", {})
    for key in list(counts):
        if key not in failing_keys:
            del counts[key]
    for key in failing_keys:
        counts[key] = counts.get(key, 0) + 1
    return counts


PIP_KEEP_DAYS = 30


def prune(state: dict, active_keys: set[str], now: datetime | None = None) -> None:
    """Glöm nycklar som inte längre är aktuella, så att en framtida återkomst rapporteras på nytt.

    Veckonycklar för pip ('pip:...') finns kvar i PIP_KEEP_DAYS dagar: de är det som hindrar att
    den långsamma pip-kontrollen körs varje dygn.
    """
    now = now or datetime.now()
    reported = state.setdefault("reported", {})
    for key in list(reported):
        if key in active_keys:
            continue
        if key.startswith("pip:"):
            try:
                if now - datetime.fromisoformat(reported[key]) < timedelta(days=PIP_KEEP_DAYS):
                    continue
            except ValueError:
                pass
        del reported[key]
