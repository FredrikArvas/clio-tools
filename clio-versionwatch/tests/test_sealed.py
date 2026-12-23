"""Tester för _check_sealed (förseglad server). Ingen server, inget nätverk."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import os_checks  # noqa: E402
from report import SECTIONS, severity  # noqa: E402


def _run(tmp_path, monkeypatch, files: dict[str, str]):
    monkeypatch.setenv("CLIO_SECRETS_DIR", str(tmp_path / "run"))
    (tmp_path / "run").mkdir()
    for n, v in files.items():
        (tmp_path / "run" / n).write_text(v, encoding="utf-8")
    lst = tmp_path / "secrets.list"
    lst.write_text("a  # x\nb\n", encoding="utf-8")
    findings, overview = [], []
    os_checks._check_sealed(findings, overview, lst)
    return findings, overview


def test_sealed_when_missing(tmp_path, monkeypatch):
    findings, overview = _run(tmp_path, monkeypatch, {"a": "x"})
    assert [f.kind for f in findings] == ["os_sealed"]
    assert "b" in findings[0].detail and "clio-unseal" in findings[0].detail
    assert "FÖRSEGLAD" in overview[0]
    assert severity(findings[0], {}) == "hög"
    assert "os_sealed" in dict(SECTIONS)


def test_unsealed_gives_no_finding(tmp_path, monkeypatch):
    findings, overview = _run(tmp_path, monkeypatch, {"a": "x", "b": "y"})
    assert findings == [] and "alla 2 finns" in overview[0]


def test_no_list_no_check(tmp_path):
    findings, overview = [], []
    os_checks._check_sealed(findings, overview, tmp_path / "saknas.list")
    assert findings == [] and overview == []
