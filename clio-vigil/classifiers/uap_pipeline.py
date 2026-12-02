"""
clio-vigil — classifiers/uap_pipeline.py
=========================================
Kör UAP-extraktionen på vigil_items (UFO-domänen) och skapar pending
uap.encounter-poster i Odoo (med passager och artikellänk) för manuellt
godkännande. Ett poddavsnitt där flera berättar kan ge flera encounters.

Vilka poster som tas:
  - poster MED transkript (transcribed, captioned och senare tillstånd) —
    poddar klassas först efter transkribering, aldrig på titel
  - textposter (RSS/webb utan ljud) i queued med description ≥ MIN_TEXT_CHARS

Markering: raw_metadata.uap_extract sätts när en post är klar, så den inte tas
igen. Textposter flyttas dessutom queued → uap_classified (som tidigare);
poster med transkript har redan passerat det steget och får bara markeringen.

Kvalitet före tid: vid kvotgräns avbryts körningen, och vid tillfälliga fel
(claude -p, Odoo-artikel saknas) lämnas posten omarkerad till nästa körning.
Bestående fel (transkriptfilen saknas) markeras med fel så posten inte blockerar
kön.
"""

from __future__ import annotations

import datetime
import json
import logging
import sqlite3
from typing import Callable

from claude_backend import SubscriptionLimitError
from classifiers import uap_encounter_writer, uap_extractor
from summarizer import MIN_TEXT_CHARS

logger = logging.getLogger(__name__)

_NEW_STATE = "uap_classified"
EXTRACT_VERSION = 1
TRANSCRIPT_STATES = ("transcribed", "captioned", "summarized", "indexed", "notified", _NEW_STATE)
TEXT_SOURCE_TYPES = ("rss", "google_news", "web")


def _ensure_state(conn: sqlite3.Connection) -> None:
    """Lägg till uap_classified som giltigt tillstånd om det saknas."""
    conn.execute(
        "UPDATE vigil_items SET state = state WHERE state = ?",
        (_NEW_STATE,),
    )


def _get_candidates(conn: sqlite3.Connection, max_items: int = 50) -> list[dict]:
    """Poster att extrahera ur: transkriberade, samt textposter utan ljud."""
    state_marks = ",".join("?" * len(TRANSCRIPT_STATES))
    type_marks = ",".join("?" * len(TEXT_SOURCE_TYPES))
    rows = conn.execute(
        f"""
        SELECT id, url, title, description, source_name, published_at, state,
               transcript_path
        FROM vigil_items
        WHERE domain = 'ufo'
          AND title IS NOT NULL
          AND json_extract(COALESCE(raw_metadata, '{{}}'), '$.uap_extract') IS NULL
          AND (
                (transcript_path IS NOT NULL AND state IN ({state_marks}))
             OR (state = 'queued'
                 AND transcript_path IS NULL
                 AND source_type IN ({type_marks})
                 AND LENGTH(COALESCE(description, '')) >= ?
                 AND COALESCE(json_extract(COALESCE(raw_metadata, '{{}}'),
                                           '$.enclosure_url'), '') = '')
          )
        ORDER BY priority_score DESC
        LIMIT ?
        """,
        (*TRANSCRIPT_STATES, *TEXT_SOURCE_TYPES, MIN_TEXT_CHARS, max_items),
    ).fetchall()
    return [
        {
            "id": r[0], "url": r[1], "title": r[2], "description": r[3] or "",
            "source_name": r[4] or "", "published_at": r[5] or "",
            "state": r[6], "transcript_path": r[7],
        }
        for r in rows
    ]


def _mark_done(conn: sqlite3.Connection, item: dict, found: int,
               encounter_ids: list[int], errors: int = 0, failure: str = "") -> None:
    """Sätt uap_extract-markeringen; textposter flyttas dessutom till uap_classified."""
    marker = {
        "version": EXTRACT_VERSION,
        "at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "incidents": found,
        "encounter_ids": encounter_ids,
        "errors": errors,
    }
    if failure:
        marker["failure"] = failure
    state_sql = ""
    if item["state"] == "queued":
        state_sql = ", state = ?, state_updated_at = datetime('now')"
    params = [json.dumps(marker)]
    if state_sql:
        params.append(_NEW_STATE)
    params.append(item["id"])
    conn.execute(
        f"""
        UPDATE vigil_items
        SET raw_metadata = json_patch(COALESCE(raw_metadata, '{{}}'),
                                      json_object('uap_extract', json(?))){state_sql}
        WHERE id = ?
        """,
        params,
    )
    conn.commit()


def _process_item(conn, odoo_env, item: dict, extract: Callable, counts: dict) -> None:
    """Extrahera, skriv till Odoo och markera en post. Kastar vidare tillfälliga fel."""
    try:
        result = extract(
            item["title"],
            transcript_path=item["transcript_path"],
            description=item["description"],
        )
    except (FileNotFoundError, ValueError) as exc:
        logger.error("  Transkriptet går inte att läsa [%s]: %s", item["title"][:40], exc)
        counts["errors"] += 1
        _mark_done(conn, item, 0, [], failure=str(exc)[:200])
        return

    candidates = result["candidates"]
    if candidates and odoo_env is None:
        raise uap_encounter_writer.ArticleMissingError("Ingen Odoo-anslutning")
    encounter_ids = (uap_encounter_writer.write_incidents(odoo_env, item, candidates)
                     if candidates else [])

    counts["classified"] += 1
    counts["candidates"] += len(candidates)
    counts["imported"] += len(encounter_ids)
    counts["errors"] += result["errors"]
    if not candidates:
        counts["skipped"] += 1
    if len(candidates) >= 2:
        counts["multi"] += 1
    logger.info("  %d incident(er), %d kandidat(er) | %s",
                len(result["incidents"]), len(candidates), item["title"][:50])
    _mark_done(conn, item, len(result["incidents"]), encounter_ids, errors=result["errors"])


def run_uap_classifier(
    conn: sqlite3.Connection,
    odoo_env,
    max_items: int = 50,
    dry_run: bool = False,
    extract: Callable = uap_extractor.extract_incidents,
) -> dict:
    """
    Extrahera och klassa incidenter ur UAP-poster och skapa pending-encounters.

    Returns:
        dict med counts: classified (poster klara), candidates (incidenter som
        blev encounters), imported, skipped (poster utan incident), multi
        (poster med två eller fler), errors, deferred (väntar på kvot).
    """
    _ensure_state(conn)
    items = _get_candidates(conn, max_items)
    logger.info("[uap-classify] %d poster att gå igenom", len(items))

    counts = {"classified": 0, "candidates": 0, "imported": 0, "skipped": 0,
              "multi": 0, "errors": 0, "deferred": 0}
    is_local_model_down = False

    for position, item in enumerate(items):
        if dry_run:
            logger.info("  [DRY] %s (%s)", item["title"][:60], item["state"])
            counts["classified"] += 1
            continue
        if is_local_model_down and item["transcript_path"]:
            counts["deferred"] += 1
            continue
        try:
            _process_item(conn, odoo_env, item, extract, counts)
        except SubscriptionLimitError:
            logger.warning("[uap-classify] Kvotgräns — resten väntar till nästa körning")
            counts["deferred"] += len(items) - position
            break
        except uap_extractor.ExtractionError as exc:
            logger.error("  Lokal modell nere: %s — transkriberade poster väntar", exc)
            is_local_model_down = True
            counts["deferred"] += 1
        except Exception as exc:
            # Tillfälligt (claude -p, Odoo): posten lämnas omarkerad och tas igen
            logger.error("  Fel [%s]: %s", item["title"][:40], exc)
            counts["errors"] += 1

    logger.info(
        "[uap-classify] Klar: %d poster, %d encounters (%d poster med flera), %d utan incident",
        counts["classified"], counts["imported"], counts["multi"], counts["skipped"],
    )
    return counts
