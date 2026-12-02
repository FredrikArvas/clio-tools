"""
clio-vigil — classifiers/uap_encounter_writer.py
=================================================
Skriver klassade incidenter till uap (Odoo): ett pending uap.encounter per
incident, en uap.encounter.passage (position, citat, talare) och en länk till
postens clio.media.article via article_ids.

Länken mellan vigil och uap går alltså via clio.media.article — vigil.item och
uap.encounter känner inte till varandra.

Idempotent: encounter_id är deterministiskt (post-URL + position), så en
omkörning hittar encounters som redan finns och skapar inga dubbletter.
Encounters som sammanslagits eller godkänts rörs aldrig.
"""

from __future__ import annotations

import datetime
import hashlib
import logging

logger = logging.getLogger(__name__)

ENCOUNTER_ID_PREFIX = "VIGIL"
PASSAGE_CREATED_BY = "vigil"
POSITION_BUCKET_SECONDS = 60


class ArticleMissingError(RuntimeError):
    """Postens clio.media.article finns inte (än). Synken skapar den; försök igen nästa körning."""


def as_odoo_id(value) -> int | None:
    """Odoo-id som int ur int, post eller postmängd (olika connector-svar)."""
    if value is None or value is False:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, (list, tuple)):
        return as_odoo_id(value[0]) if value else None
    for attribute in ("id", "ids"):
        found = getattr(value, attribute, None)
        if found:
            return as_odoo_id(found)
    return int(value)


def encounter_key(url: str, incident: dict, index: int) -> str:
    """Stabil nyckel: samma post och samma minut i ljudet ger samma encounter_id."""
    start = incident.get("start_seconds")
    position = start // POSITION_BUCKET_SECONDS if start is not None else index
    digest = hashlib.sha1(f"{url}|{position}".encode("utf-8")).hexdigest()[:10]
    return f"{ENCOUNTER_ID_PREFIX}_{digest}"


def _date_observed(incident: dict) -> str | bool:
    """Datetime-sträng bara när hela datumet är känt — annars hamnar texten i research_notes."""
    iso = incident.get("date_iso")
    return f"{iso} 12:00:00" if iso else False


def _research_notes(item: dict, incident: dict) -> str:
    lines = [
        f"[SRC] {item['url']}",
        f"[AUTO] Klassificerat {datetime.date.today()} av clio-vigil "
        f"(roll: {incident['source_role']}, säkerhet: {incident['confidence']:.0%})",
    ]
    if incident.get("speaker"):
        lines.append(f"Talare: {incident['speaker']}")
    if incident.get("date_text"):
        lines.append(f"Tidpunkt enligt källan: {incident['date_text']}")
    if incident.get("quote"):
        lines.append(f'Citat: "{incident["quote"]}"')
    return "\n".join(lines)


def build_encounter_vals(item: dict, incident: dict, article_id: int, key: str) -> dict:
    vals = {
        "encounter_id":           key,
        "title_en":               incident["title"],
        "description_sv":         incident["summary"],
        "location":               incident.get("location") or False,
        "date_observed":          _date_observed(incident),
        "research_notes":         _research_notes(item, incident),
        "encounter_class":        incident["encounter_class"],
        "discourse_level":        incident["discourse_level"],
        "official_response":      incident["official_response"],
        "eth_origin":             incident["eth_origin"],
        "intelligence_indicator": incident["intelligence_indicator"],
        "status":                 "pending",
        "article_ids":            [(4, article_id)],
    }
    for field in ("obs_antigravity", "obs_instant_accel", "obs_hypersonic",
                  "obs_low_observability", "obs_transmedium"):
        vals[field] = incident[field]
    return vals


def build_passage_vals(incident: dict, encounter_id: int, article_id: int) -> dict:
    return {
        "encounter_id":  encounter_id,
        "article_id":    article_id,
        "start_seconds": incident.get("start_seconds") or 0,
        "end_seconds":   incident.get("end_seconds") or 0,
        "quote":         incident.get("quote") or False,
        "speaker":       incident.get("speaker") or False,
        "source_role":   incident["source_role"],
        "created_by":    PASSAGE_CREATED_BY,
        "confidence":    incident["confidence"],
    }


def find_article_id(odoo_env, url: str) -> int:
    rows = odoo_env["clio.media.article"].search_read([("url", "=", url)], ["id"], limit=1)
    if not rows:
        raise ArticleMissingError(f"Ingen clio.media.article för {url}")
    return int(rows[0]["id"])


def _ensure_article_link(Encounter, encounter_id: int, article_id: int) -> None:
    Encounter.write([encounter_id], {"article_ids": [(4, article_id)]})


def _ensure_passage(Passage, incident: dict, encounter_id: int, article_id: int) -> None:
    """Passagen kan saknas om en tidigare körning föll mellan encounter och passage."""
    found = Passage.search_read(
        [("encounter_id", "=", encounter_id), ("article_id", "=", article_id)],
        ["id"], limit=1)
    if not found:
        Passage.create(build_passage_vals(incident, encounter_id, article_id))


def write_incidents(odoo_env, item: dict, incidents: list[dict]) -> list[int]:
    """
    Skapa encounters + passager för incidenterna. Returnerar encounter-id:n
    (nya och redan existerande) i samma ordning som incidenterna.

    Raises:
        ArticleMissingError: artikeln saknas i Odoo.
    """
    article_id = find_article_id(odoo_env, item["url"])
    Encounter = odoo_env["uap.encounter"]
    Passage = odoo_env["uap.encounter.passage"]
    encounter_ids: list[int] = []

    for index, incident in enumerate(incidents):
        key = encounter_key(item["url"], incident, index)
        existing = Encounter.search_read([("encounter_id", "=", key)], ["id"], limit=1)
        if existing:
            encounter_id = int(existing[0]["id"])
            _ensure_article_link(Encounter, encounter_id, article_id)
            logger.info("  Encounter %s finns redan (id=%s)", key, encounter_id)
        else:
            encounter_id = as_odoo_id(Encounter.create(
                build_encounter_vals(item, incident, article_id, key)))
            logger.info("  → uap.encounter skapad: id=%s [%s]", encounter_id, key)
        _ensure_passage(Passage, incident, encounter_id, article_id)
        encounter_ids.append(encounter_id)
    return encounter_ids
