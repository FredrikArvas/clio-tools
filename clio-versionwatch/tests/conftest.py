"""Gemensam testuppsättning: testerna ska aldrig läsa serverns riktiga secrets.list."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import os_checks  # noqa: E402


@pytest.fixture(autouse=True)
def _no_real_secrets_list(monkeypatch, tmp_path):
    monkeypatch.setattr(os_checks, "SECRETS_LIST", tmp_path / "ingen-secrets.list")
