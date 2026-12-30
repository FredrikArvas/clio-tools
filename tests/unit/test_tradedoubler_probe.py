"""Tester för clio-library/tradedoubler_probe.py. Inga nätverksanrop."""

import importlib.util
import io
import urllib.error
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[2] / "clio-library" / "tradedoubler_probe.py"
_SPEC = importlib.util.spec_from_file_location("tradedoubler_probe", _PATH)
probe = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(probe)

TOKEN = "a" * 40
ISBN = "9789100192655"


def test_token_is_read_from_env_file(tmp_path, monkeypatch):
    monkeypatch.delenv(probe.TOKEN_VARIABLE, raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(f'{probe.TOKEN_VARIABLE}="{TOKEN}"\n', encoding="utf-8")
    assert probe.read_token(env_file) == TOKEN


def test_missing_token_is_reported(tmp_path, monkeypatch):
    monkeypatch.delenv(probe.TOKEN_VARIABLE, raising=False)
    with pytest.raises(probe.ProbeError, match=probe.TOKEN_VARIABLE):
        probe.read_token(tmp_path / ".env")


def test_url_uses_matrix_syntax():
    assert probe.build_url("products", "t", fid=7, isbn=ISBN) == (
        f"https://api.tradedoubler.com/1.0/products.json;fid=7;isbn={ISBN}?token=t")


def test_http_error_never_shows_token(monkeypatch):
    def refuse(url, timeout):
        body = io.BytesIO(f"bad token {TOKEN}".encode())
        raise urllib.error.HTTPError(url, 403, "Forbidden", {}, body)

    monkeypatch.setattr(probe.urllib.request, "urlopen", refuse)
    with pytest.raises(probe.ProbeError) as raised:
        probe.fetch_json("productFeeds", TOKEN)
    assert "403" in str(raised.value)
    assert TOKEN not in str(raised.value)


def test_bookshop_is_recognised_by_program_or_name():
    assert probe.bookshop_name({"programs": [{"programId": 362}]}) == "Bokus"
    assert probe.bookshop_name({"name": "Adlibris SE", "programs": []}) == "Adlibris"
    assert probe.bookshop_name({"name": "Skor", "programs": [{"programId": 5}]}) is None


def test_csv_gives_clean_isbns_spread_over_the_file(tmp_path):
    rows = "".join(f"Bok {i};97891000000{i:02d};\n" for i in range(10))
    csv_file = tmp_path / "bocker.csv"
    csv_file.write_text("titel;isbn13;isbn\n" + rows + "Utan;;\n", encoding="utf-8-sig")
    assert probe.read_isbns(csv_file, 2) == ["9789100000000", "9789100000005"]


def test_search_falls_back_to_ean(monkeypatch):
    product = {"name": "Testboken", "description": "Om allt",
               "productImage": {"url": "https://example.test/o.jpg"},
               "offers": [{"productUrl": "https://example.test/k"}]}
    monkeypatch.setattr(probe, "fetch_json",
                        lambda service, token, **m: {"products": [product] if "ean" in m else []})
    assert probe.search_isbn(TOKEN, 1, ISBN) == {
        "title": "Testboken", "has_image": True, "description_length": 7, "has_link": True}


def test_no_bookshop_feed_gives_own_exit_code(monkeypatch):
    monkeypatch.setenv(probe.TOKEN_VARIABLE, TOKEN)
    monkeypatch.setattr(probe, "fetch_json",
                        lambda service, token, **m: {"feeds": [{"feedId": 1, "name": "Skor"}]})
    assert probe.main([]) == probe.EXIT_NO_BOOKSHOP_FEED
