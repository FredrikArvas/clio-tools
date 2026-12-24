"""
run_control.py — start, öppna och återuppta en körning i clio-research v2.

Skapar körkatalogen, sparar det normaliserade protokollet och gör ett sparat
tillstånd redo att köras vidare. Själva flödet ligger i pipeline.py.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

import run_state as rs
from contact import redact

BASE_DIR = Path(__file__).parent
INBOX_DIR = BASE_DIR / "inbox"
PROTOCOL_JSON = "protocol.json"


def runs_dir() -> Path:
    """Läses vid anrop, så att CLIO_RESEARCH_RUNS_DIR kan sättas efter import (tester)."""
    return Path(os.environ.get("CLIO_RESEARCH_RUNS_DIR", rs.RUNS_DIR))


def log_line(run_dir: Path, line: str) -> None:
    """Rad i run.log, med kontaktadressen bortmaskad."""
    rs.append_run_log(run_dir, redact(line))


def start_run(protocol_ref: str, inbox_dir: Path | None = None, base: Path | None = None,
              niva: str | None = None, now: datetime | None = None,
              save_to: str | None = None) -> tuple[rs.RunState, Path, dict]:
    """Läs protokollet, skapa körkatalogen och spara det normaliserade protokollet.

    Raises:
        protocol_parser.ProtocolError: ofullständigt protokoll.
        FileNotFoundError: protokollfilen saknas.
    """
    import protocol_parser as pp
    path = pp.find_protocol(protocol_ref, inbox_dir or INBOX_DIR)
    protocol = pp.load_protocol(path)
    if niva:
        if niva not in pp.LEVELS:
            raise pp.ProtocolError([f"nivå {niva!r} är inte en av {', '.join(pp.LEVELS)}"], path)
        protocol["niva"] = niva
    if save_to:
        protocol["output"] = dict(protocol.get("output") or {}, save_to=save_to)
    run_id = f"{protocol['protocol_id']}_{(now or datetime.now()).strftime('%Y%m%d_%H%M%S')}"
    state, run_dir = rs.create_run(run_id, path, base or runs_dir())
    state.protocol_id = protocol["protocol_id"]
    (run_dir / PROTOCOL_JSON).write_text(json.dumps(protocol, ensure_ascii=False, indent=2) + "\n",
                                         encoding="utf-8")
    log_line(run_dir, f"protokoll {path.name} ({protocol['format']}), nivå {protocol['niva']}, "
                      f"spridning {protocol['spridning']}")
    rs.save_state(state, run_dir)
    return state, run_dir, protocol


def open_run(run_id: str, base: Path | None = None) -> tuple[rs.RunState, Path, dict]:
    run_dir = (base or runs_dir()) / run_id
    if not (run_dir / rs.STATE_FILE).exists():
        raise FileNotFoundError(f"Ingen körning {run_id} i {run_dir.parent}")
    protocol = json.loads((run_dir / PROTOCOL_JSON).read_text(encoding="utf-8"))
    return rs.load_state(run_dir), run_dir, protocol


def prepare_resume(state: rs.RunState, run_dir: Path, force: bool = False) -> bool:
    """Gör tillståndet redo att köras vidare. False om det inte finns något att göra."""
    if state.status == "paused_limit":
        state.current_step = rs.resume(state)
        log_line(run_dir, f"återupptas från {state.current_step}")
        return True
    if state.status in ("ready_for_human", "delivered"):
        return False
    if state.status == "needs_human":
        if not force:
            return False
        state.history.append({"at": rs._now(), "status": "resumed", "step": state.current_step,
                              "note": "--force efter needs_human"})
        log_line(run_dir, f"återupptas med --force från {state.current_step}")
        return True
    log_line(run_dir, f"återupptas efter avbrott i {state.current_step} (status {state.status})")
    return True
