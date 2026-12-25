"""connectors/core_api.py — CORE API (open access fulltext)."""

from __future__ import annotations

import os
import time
import logging
import requests

from source_model import make_source_id

BASE_URL = "https://api.core.ac.uk/v3/search/works"
SLEEP = 0.5

logger = logging.getLogger(__name__)


def search(query: str, max_results: int = 50) -> list[dict]:
    """Sök CORE. Returnerar normaliserade källobjekt."""
    api_key = os.getenv("CORE_API_KEY", "")
    if not api_key:
        logger.warning("CORE_API_KEY saknas — CORE-sökning hoppas över")
        return []

    headers = {"Authorization": f"Bearer {api_key}"}
    params = {
        "q": query,
        "limit": min(max_results, 100),
        "stats": "false",
    }

    results = []
    try:
        resp = _get(BASE_URL, params, headers)
        for item in resp.get("results") or []:
            try:
                src = _normalize(item)
            except (AttributeError, IndexError, TypeError, ValueError) as e:   # en trasig post stoppar inte sökningen
                logger.info("CORE: post hoppas över (%s)", e)
                continue
            if src:
                results.append(src)
            if len(results) >= max_results:
                break
    except Exception as e:
        logger.warning("CORE sökning misslyckades: %s", e)

    return results


def _get(url: str, params: dict, headers: dict) -> dict:
    for attempt in range(3):
        try:
            r = requests.get(url, params=params, headers=headers, timeout=30)
            if r.status_code == 429:
                time.sleep(2 ** attempt * 10)
                continue
            r.raise_for_status()
            time.sleep(SLEEP)
            return r.json()
        except requests.RequestException as e:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt * 3)
    return {}


def _normalize(item: dict) -> dict | None:
    title = item.get("title") or ""
    if not title:
        return None

    authors = []
    for a in (item.get("authors") or [])[:5]:
        name = a.get("name") if isinstance(a, dict) else str(a)
        if name:
            authors.append(name)

    doi = item.get("doi")
    year = item.get("yearPublished")
    if isinstance(year, str):
        year = int(year) if year.isdigit() else None

    return {
        "source_id": make_source_id(title, year, doi),
        "title": title,
        "authors": authors,
        "year": year,
        "language": item.get("language", {}).get("name") if isinstance(item.get("language"), dict) else item.get("language"),
        "database": "core",
        "region": None,
        "abstract": item.get("abstract"),
        "fulltext_url": item.get("downloadUrl") or next(iter(item.get("sourceFulltextUrls") or []), None),
        "doi": doi,
        "journal": next((j.get("title") for j in item.get("journals") or [] if isinstance(j, dict)), None),
        "phase_found": None,
        "raw_score": None,
    }
