import os

import pytest

from clio_core import vault


def test_get_secret_reads_and_strips_newline(tmp_path, monkeypatch):
    monkeypatch.setenv("CLIO_SECRETS_DIR", str(tmp_path))
    (tmp_path / "svc-x").write_text("hemligt\n", encoding="utf-8")
    assert vault.get_secret("svc-x") == "hemligt"
    assert vault.has_secret("svc-x")


def test_sealed_raises_without_leaking(tmp_path, monkeypatch):
    monkeypatch.setenv("CLIO_SECRETS_DIR", str(tmp_path))
    with pytest.raises(vault.SealedError) as e:
        vault.get_secret("svc-x")
    assert "förseglad" in str(e.value) and "svc-x" in str(e.value)


def test_empty_file_counts_as_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("CLIO_SECRETS_DIR", str(tmp_path))
    (tmp_path / "svc-x").write_text("\n", encoding="utf-8")
    with pytest.raises(vault.SealedError):
        vault.get_secret("svc-x")
    assert not vault.has_secret("svc-x")


@pytest.mark.parametrize("bad", ["../etc/passwd", "a/b", "", ".x", "x y"])
def test_bad_names_rejected(bad, tmp_path, monkeypatch):
    monkeypatch.setenv("CLIO_SECRETS_DIR", str(tmp_path))
    with pytest.raises(ValueError):
        vault.get_secret(bad)


def test_missing_and_list(tmp_path, monkeypatch):
    monkeypatch.setenv("CLIO_SECRETS_DIR", str(tmp_path))
    (tmp_path / "a").write_text("1", encoding="utf-8")
    assert vault.missing_secrets(["a", "b"]) == ["b"]
    lst = tmp_path / "secrets.list"
    lst.write_text("# kommentar\na   # första\n\nb\n", encoding="utf-8")
    assert vault.read_secret_list(lst) == ["a", "b"]


def test_bom_and_crlf_are_stripped(tmp_path, monkeypatch):
    monkeypatch.setenv("CLIO_SECRETS_DIR", str(tmp_path))
    (tmp_path / "svc-x").write_bytes("\ufeffl\u00f6sen\r\n".encode("utf-8"))
    assert vault.get_secret("svc-x") == "l\u00f6sen"
