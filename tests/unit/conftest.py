"""Gemensamt för enhetstesterna: inga anrop till Ollama (clio-research passage_selector)."""

import pytest


@pytest.fixture(autouse=True)
def _no_ollama_embedding(monkeypatch):
    monkeypatch.setenv("CLIO_RESEARCH_EMBED", "0")
