"""Gemensam testuppsättning: testerna ska aldrig läsa serverns riktiga secrets.list."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import claude_checks  # noqa: E402
import os_checks  # noqa: E402


@pytest.fixture(autouse=True)
def _no_real_secrets_list(monkeypatch, tmp_path):
    monkeypatch.setattr(os_checks, "SECRETS_LIST", tmp_path / "ingen-secrets.list")


@pytest.fixture(autouse=True)
def _no_real_claude(monkeypatch):
    """Inget test får anropa Claude på riktigt."""
    def refuse():
        raise RuntimeError("avstängt i tester")
    monkeypatch.setattr(claude_checks, "_load_runner", refuse)
