"""
claude_checks.py — fungerar Claude-inloggningen på servern?

    claude_auth   `claude -p` nekas inloggning. Då står vigil, research och bedömningen stilla.

Ett minimalt anrop på minsta modellen per körning. Jobb som laddar rot-.env kan få en
CLAUDE_CODE_OAUTH_TOKEN därifrån som går före `claude auth login`, så finns den provas båda vägarna.
Andra fel (kvot, timeout) blir inget fynd, bara en rad i översikten.
"""

from __future__ import annotations

import logging
import os
import subprocess
import tempfile
from datetime import date
from pathlib import Path
from typing import Callable

from assess import _load_claude_runner
from versions import Finding

MODEL = "claude-haiku-4-5-20251001"
TOKEN_ENV = "CLAUDE_CODE_OAUTH_TOKEN"
PROMPT = "Svara endast OK"
TIMEOUT_S = 120
ROW = "Claude-inloggning"

log = logging.getLogger(__name__)


def _load_runner():
    return _load_claude_runner()


def _without_token(command: list[str], **kwargs):
    """subprocess.run utan token ur miljön, så att CLI:t använder `claude auth login`."""
    kwargs["env"] = {k: v for k, v in kwargs["env"].items() if k != TOKEN_ENV}
    return subprocess.run(command, **kwargs)


def _paths() -> list[tuple[str, dict]]:
    """(namn på inloggningsvägen, extra argument till run_claude)."""
    if os.environ.get(TOKEN_ENV):
        return [("token i .env", {}), ("auth login", {"runner": _without_token})]
    return [("auth login", {})]


def check(today: date, module=None, workdir: Path | None = None) -> tuple[list[Finding], list[str]]:
    findings: list[Finding] = []
    failures: list[str] = []
    try:
        module = module or _load_runner()
        workdir = workdir or Path(tempfile.gettempdir()) / "versionwatch-claude"
        workdir.mkdir(parents=True, exist_ok=True)
        for path, extra in _paths():
            result = module.run_claude("analyst", PROMPT, MODEL, workdir, timeout_s=TIMEOUT_S, **extra)
            log.info("Claude-test (%s): %s, tokens %s", path, result.status, result.usage)
            if result.is_ok:
                continue
            failures.append(f"{path}: {result.message[:120]}")
            if result.message.startswith(module.AUTH_PREFIX):
                findings.append(Finding(
                    "claude_auth", "Claude", f"claude_auth:{path}",
                    f"Claude-inloggningen på servern fungerar inte ({path})",
                    detail=result.message[:300], remind_days=1, rank=0))
    except Exception as exc:  # noqa: BLE001 — testet får aldrig stoppa rapporten
        log.warning("Claude-testet kunde inte köras: %s", exc)
        failures.append(str(exc)[:120])
    status = "; ".join(failures)
    if not failures:
        return findings, [f"  {ROW:<26}{'':<16}fungerar"]
    label = "NEKAD" if findings else "ej testad"
    return findings, [f"  {ROW:<26}{label:<16}{status}"]
