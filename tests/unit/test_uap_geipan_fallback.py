"""GEIPAN-importen ska falla tillbaka på arkivkopian när geipan.fr är nere."""
import ast
import io
import urllib.error
import urllib.request
from pathlib import Path

import pytest

SOURCE = Path(__file__).parents[2] / "clio-uap" / "uap_import_geipan.py"


def load_download(tmp_path, responses):
    """Laddar bara nedladdningsfunktionerna; skriptet loggar annars in i Odoo vid import."""
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    functions = [n for n in tree.body
                 if isinstance(n, ast.FunctionDef) and n.name in ("download_xlsx", "fetch_xlsx")]

    def urlopen(req, timeout):
        result = responses[req.full_url]
        if isinstance(result, Exception):
            raise result
        return io.BytesIO(result)

    fake_request = type("R", (), {"Request": urllib.request.Request, "urlopen": staticmethod(urlopen)})
    namespace = {
        "Path": Path, "UA": "test", "CACHE_MAX_DAYS": 7,
        "CACHE_PATH": tmp_path / "cas.xlsx",
        "GEIPAN_EXPORT_URL": "https://live.test/cas",
        "GEIPAN_ARCHIVE_URL": "https://archive.test/cas",
        "urllib": type("U", (), {"request": fake_request}),
    }
    exec(compile(ast.Module(body=functions, type_ignores=[]), str(SOURCE), "exec"), namespace)
    return namespace["download_xlsx"]


def unavailable():
    return urllib.error.HTTPError("https://live.test/cas", 503, "Service Unavailable", {}, None)


def test_archive_copy_used_when_site_is_down(tmp_path):
    download = load_download(tmp_path, {"https://live.test/cas": unavailable(),
                                        "https://archive.test/cas": b"PKarkiv"})
    assert download().read_bytes() == b"PKarkiv"


def test_error_page_from_both_sources_fails_without_caching(tmp_path):
    download = load_download(tmp_path, {"https://live.test/cas": b"<html>",
                                        "https://archive.test/cas": b"<html>"})
    with pytest.raises(ValueError):
        download()
    assert not (tmp_path / "cas.xlsx").exists()
