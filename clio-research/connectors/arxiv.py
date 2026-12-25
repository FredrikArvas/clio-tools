"""connectors/arxiv.py — arXiv (export.arxiv.org/api/query, Atom).

Protokollen pekar ut arXiv som webbmål och fasdatabas, men search_runner kände inte namnet
("Okänd databas: arxiv — hoppas över"). arXiv ber om högst ett anrop var tredje sekund.
"""

from __future__ import annotations

import logging
import re
import time
import xml.etree.ElementTree as ET

import requests

from source_model import make_source_id

BASE_URL = "https://export.arxiv.org/api/query"
SLEEP = 3.0
TIMEOUT = 30
NS = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}

logger = logging.getLogger(__name__)
_last_call = 0.0


def search(query: str, max_results: int = 50, get=None) -> list[dict]:
    """Sök arXiv. Returnerar normaliserade källobjekt (samma fält som övriga connectorer)."""
    words = [w for w in re.findall(r"[\w-]+", query) if len(w) > 1][:8]
    if not words:
        return []
    # alla ord måste finnas (arXiv tolkar "all:a b" som ett eller-sök)
    params = {"search_query": " AND ".join(f"all:{w}" for w in words), "start": 0,
              "max_results": min(max_results, 100)}
    try:
        text = (get or _get)(BASE_URL, params)
    except Exception as e:                       # nätfel stoppar aldrig insamlingen
        logger.warning("arXiv-sökning misslyckades: %s", e)
        return []
    return parse_feed(text)[:max_results]


def _get(url: str, params: dict) -> str:
    global _last_call
    wait = SLEEP - (time.monotonic() - _last_call)
    if wait > 0:
        time.sleep(wait)
    r = requests.get(url, params=params, timeout=TIMEOUT,
                     headers={"User-Agent": "clio-research/2 (research pipeline)"})
    _last_call = time.monotonic()
    r.raise_for_status()
    return r.text


def _text(el, path: str) -> str:
    found = el.find(path, NS)
    return " ".join((found.text or "").split()) if found is not None and found.text else ""


def parse_feed(text: str) -> list[dict]:
    try:
        root = ET.fromstring(text)
    except ET.ParseError as e:
        logger.warning("arXiv: svaret gick inte att tolka (%s)", e)
        return []
    out = []
    for entry in root.findall("a:entry", NS):
        title = _text(entry, "a:title")
        abs_url = _text(entry, "a:id")
        if not title or "arxiv.org/abs/" not in abs_url:
            continue
        arxiv_id = re.sub(r"v\d+$", "", abs_url.rsplit("/abs/", 1)[-1])
        published = _text(entry, "a:published")
        year = int(published[:4]) if published[:4].isdigit() else None
        doi = _text(entry, "arxiv:doi") or f"10.48550/arxiv.{arxiv_id}".lower()
        pdf = next((l.get("href") for l in entry.findall("a:link", NS) if l.get("title") == "pdf"), None)
        authors = [_text(a, "a:name") for a in entry.findall("a:author", NS)][:5]
        out.append({
            "source_id": make_source_id(title, year, doi),
            "title": title,
            "authors": [a for a in authors if a],
            "year": year,
            "language": "en",
            "database": "arxiv",
            "region": None,
            "abstract": _text(entry, "a:summary") or None,
            "fulltext_url": pdf or f"https://arxiv.org/pdf/{arxiv_id}",
            "url": f"https://arxiv.org/abs/{arxiv_id}",
            "doi": doi,
            "external_id": arxiv_id,
            "journal": _text(entry, "arxiv:journal_ref") or None,
            "source_type": "preprint",
            "phase_found": None,
            "raw_score": None,
        })
    return out
