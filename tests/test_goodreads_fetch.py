"""Tester för sammanslagningen av Goodreads-hyllor (clio-library/goodreads_fetch.py)."""
import sys
from pathlib import Path

import pytest

pytest.importorskip("playwright")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "clio-library"))

from goodreads_fetch import merge_shelves  # noqa: E402


def _row(book_id: str) -> dict:
    return {"book_id": book_id, "url": "", "status": "", "hyllor": ""}


def test_status_and_tags_are_merged_per_book():
    books = merge_shelves([
        ("bokkalender-2025", False, [_row("1")]),
        ("read", True, [_row("1")]),
        ("to-read", True, [_row("2")]),
    ])
    by_id = {book["book_id"]: book for book in books}
    assert len(books) == 2
    assert (by_id["1"]["status"], by_id["1"]["hyllor"]) == ("read", "read, bokkalender-2025")
    assert (by_id["2"]["status"], by_id["2"]["hyllor"]) == ("to-read", "to-read")


def test_tag_only_book_has_no_status():
    books = merge_shelves([("favoriter", False, [_row("1")])])
    assert books[0]["status"] == ""
    assert books[0]["hyllor"] == "favoriter"
