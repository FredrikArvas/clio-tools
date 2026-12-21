"""Tester för lagtext-utdragning i ingest_forensic (offline, ingen Qdrant/Ollama)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from bs4 import BeautifulSoup

import ingest_forensic as f

HTML = """
<html><body>
<h2 id="K5">5 kap. Annat</h2>
<section class="kapitel"><h2 id="K5">5 kap. Annat</h2>
  <section class="paragraf" id="K5P1"><div class="paragraf-gutter"><span class="n">1 §</span></div>
    <div class="paragraf-body"><p>Ska inte med.</p></div></section></section>
<section class="kapitel"><h2 id="K6">6 kap. Om vårdnad</h2>
  <h3 class="rubrik" id="K6R1">Inledande bestämmelser</h3>
  <section class="paragraf" id="K6P1"><div class="paragraf-gutter"><span class="n">1 §</span></div>
    <div class="paragraf-body"><p>Barn har rätt till <a>omvårdnad</a>.</p><p>Andra stycket.</p></div></section>
  <section class="paragraf" id="K6P2a"><div class="paragraf-gutter"><span class="n">2 a §</span></div>
    <div class="paragraf-body"><p>Barnets bästa.</p></div></section>
</section></body></html>
"""


def test_chapter_extracts_only_requested_chapter():
    text = f.extract_lagen_nu(BeautifulSoup(HTML, "html.parser"), "6")
    assert text.startswith("6 kap. Om vårdnad")
    assert "Inledande bestämmelser" in text
    assert "1 § Barn har rätt till omvårdnad . Andra stycket." in text or "1 § Barn har rätt till omvårdnad. Andra stycket." in text
    assert "2 a § Barnets bästa." in text
    assert "Ska inte med" not in text


def test_whole_law_includes_all_chapters():
    text = f.extract_lagen_nu(BeautifulSoup(HTML, "html.parser"), None)
    assert "Ska inte med." in text and "Barnets bästa." in text


def test_page_without_structure_returns_empty_for_fallback():
    assert f.extract_lagen_nu(BeautifulSoup("<html><p>text</p></html>", "html.parser"), "6") == ""


def test_full_chunk_text_is_kept_and_hash_is_stable():
    words = " ".join(f"ord{i}" for i in range(1200))
    chunks = f.chunk_text(words)
    assert len(chunks) == 3 and all(len(c.split()) <= f.CHUNK_MAX_WORDS for c in chunks)
    assert f.sha256(chunks[0]) == f.sha256(f.chunk_text(words)[0])


def test_collection_and_client_name_are_generic():
    assert f.FORENSIC_COLLECTION == "clio_forensic_bge"
    assert "@" not in f.HEADERS["User-Agent"]
