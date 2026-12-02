"""
clio-vigil — classifiers/uap_classifier.py
===========================================
Pass 2: Claude Sonnet via prenumerationen (`claude -p`, se claude_backend.py)
läser ett textfönster och plockar ut varje incident som berättas i det,
klassad enligt uap-modulens kriterier (clio-uap/uap_criteria.py).

Ett fönster kan innehålla flera incidenter (poddar där flera berättar), därför
returneras en lista. Vid kvotgräns kastas SubscriptionLimitError och posten
väntar till nästa körning — kvalitet går före tid, ingen lokal fallback.

Version 1 tar bara emot förstahandsberättelser (ACCEPTED_SOURCE_ROLES).
Andrahandsåterberättelser och analys klassas men blir inte encounters.
"""

from __future__ import annotations

import datetime
import importlib.util
import logging
import os
import re
import sys
from pathlib import Path

import claude_backend

logger = logging.getLogger(__name__)

CONFIDENCE_THRESHOLD = 0.70
CLASSIFIER_MODEL = os.getenv("UAP_CLASSIFIER_MODEL", claude_backend.MODEL_SONNET)
MAX_WINDOW_CHARS = 24_000

SOURCE_ROLE_FIRST_HAND = "first_hand"
SOURCE_ROLE_SECOND_HAND = "second_hand"
SOURCE_ROLE_ANALYSIS = "analysis"
VALID_SOURCE_ROLES = {SOURCE_ROLE_FIRST_HAND, SOURCE_ROLE_SECOND_HAND, SOURCE_ROLE_ANALYSIS}
# Version 1: bara förstahand. Lägg till SOURCE_ROLE_SECOND_HAND här för att
# släppa in andrahandsberättelser som pending-encounters.
ACCEPTED_SOURCE_ROLES = {SOURCE_ROLE_FIRST_HAND}

CRITERIA_PATH = Path(__file__).resolve().parents[2] / "clio-uap" / "uap_criteria.py"
_TIMESTAMP_MARKER = re.compile(r"\[\d{1,2}:\d{2}:\d{2}\]\s*")

_criteria_module = None

_TASK_PROMPT = """\
You are a UAP analyst. You are given a transcript excerpt (with [hh:mm:ss] markers),
or a short text, from a podcast, video or article. Find EVERY separate incident that is
narrated in it and classify each one.

An incident is a specific event: a sighting, close encounter, physical-evidence case or
contact claim, with something that identifies it (who, when, where, or what happened).
General discussion, speculation, news about policy and book promotion are NOT incidents.

source_role, per incident:
  "first_hand"  = the person who experienced it tells it themselves (or a named witness
                  is quoted directly)
  "second_hand" = someone retells a case they did not experience (e.g. the host
                  recounting a famous historical case)
  "analysis"    = the case is only referred to in a debate or analysis

If several people tell their own stories, return one incident per person.
Do not invent details. Leave a field null when the material does not say.

Answer ONLY with valid JSON of this shape:
{
  "incidents": [
    {
      "title": "short descriptive title in English",
      "summary_sv": "2-3 sentences in Swedish",
      "speaker": "who tells it (name if given, else a description) or null",
      "source_role": "first_hand"|"second_hand"|"analysis",
      "date_text": "when it happened, as said in the material, or null",
      "date_iso": "YYYY-MM-DD only if the full date is known, else null",
      "location": "where it happened, or null",
      "start": "hh:mm:ss marker where the story begins, or null for plain text",
      "end": "hh:mm:ss marker where it ends, or null",
      "quote": "one short verbatim sentence from the material that shows the incident",
      "confidence": 0.0-1.0,
      "encounter_class": "1"|"2"|"3"|"4"|"5",
      "discourse_level": "1"|"2"|"3"|"4"|"5",
      "official_response": "A"|"B"|"C"|"D"|"E",
      "eth_origin": "0"|"1"|"2"|"3"|"4"|"5",
      "intelligence_indicator": "0"|"1"|"2"|"3",
      "obs_antigravity": true|false,
      "obs_instant_accel": true|false,
      "obs_hypersonic": true|false,
      "obs_low_observability": true|false,
      "obs_transmedium": true|false
    }
  ]
}
Return {"incidents": []} when the material narrates no incident.
"""

_USER_TEMPLATE = """\
TITLE: {title}

MATERIAL:
{material}
"""


def load_criteria():
    """Laddar clio-uap/uap_criteria.py via importlib (clio-uap skuggar annars config/main)."""
    global _criteria_module
    if _criteria_module is None:
        spec = importlib.util.spec_from_file_location("uap_criteria", CRITERIA_PATH)
        module = importlib.util.module_from_spec(spec)
        sys.modules["uap_criteria"] = module
        spec.loader.exec_module(module)
        _criteria_module = module
    return _criteria_module


def build_system_prompt() -> str:
    return f"{_TASK_PROMPT}\n{load_criteria().CRITERIA_PROMPT}"


def parse_timestamp(value) -> int | None:
    """'00:42:15' eller '42:15' → sekunder. None för tomt eller ogiltigt."""
    if not isinstance(value, str):
        return None
    parts = value.strip().strip("[]").split(":")
    if len(parts) not in (2, 3) or not all(p.isdigit() for p in parts):
        return None
    numbers = [int(p) for p in parts]
    if len(numbers) == 2:
        numbers.insert(0, 0)
    hours, minutes, seconds = numbers
    return hours * 3600 + minutes * 60 + seconds


def _valid_iso_date(value) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        return None


def _normalize_text(text: str) -> str:
    return " ".join(_TIMESTAMP_MARKER.sub(" ", text or "").lower().split())


def _verified_quote(quote, window_text: str) -> str:
    """Citatet behålls bara om det faktiskt står i fönstret (modeller hittar på)."""
    if not isinstance(quote, str) or not quote.strip():
        return ""
    if _normalize_text(quote) in _normalize_text(window_text):
        return quote.strip()
    logger.warning("Citat saknas i källtexten och slängs: %r", quote[:80])
    return ""


def _clean_text(value, limit: int = 2000) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def _normalize_incident(raw: dict, window_text: str) -> dict:
    classification = load_criteria().normalize_classification(raw)
    role = raw.get("source_role")
    role = role if role in VALID_SOURCE_ROLES else SOURCE_ROLE_ANALYSIS
    try:
        confidence = max(0.0, min(1.0, float(raw.get("confidence", 0.0))))
    except (TypeError, ValueError):
        confidence = 0.0
    incident = {
        "title":         _clean_text(raw.get("title"), 255),
        "summary":       _clean_text(raw.get("summary_sv")),
        "speaker":       _clean_text(raw.get("speaker"), 255),
        "source_role":   role,
        "date_text":     _clean_text(raw.get("date_text"), 255),
        "date_iso":      _valid_iso_date(raw.get("date_iso")),
        "location":      _clean_text(raw.get("location"), 500),
        "start_seconds": parse_timestamp(raw.get("start")),
        "end_seconds":   parse_timestamp(raw.get("end")),
        "quote":         _verified_quote(raw.get("quote"), window_text),
        "confidence":    confidence,
        **classification,
    }
    incident["is_candidate"] = (
        role in ACCEPTED_SOURCE_ROLES
        and confidence >= CONFIDENCE_THRESHOLD
        and classification["encounter_class"] not in (False, "5")
        and bool(incident["title"])
    )
    return incident


def classify_window(title: str, window_text: str, model: str = CLASSIFIER_MODEL) -> dict:
    """
    Klassificera alla incidenter i ett textfönster.

    Returns:
        {"incidents": [normaliserade incidenter], "error": None | str}
        error sätts när svaret inte gick att tolka.

    Raises:
        claude_backend.SubscriptionLimitError: kvoten är nådd.
        RuntimeError: claude -p misslyckades (timeout, fel, tomt svar).
    """
    user_message = _USER_TEMPLATE.format(title=title, material=window_text[:MAX_WINDOW_CHARS])
    raw = claude_backend.call_subscription(build_system_prompt(), user_message, model)
    parsed = load_criteria().parse_json_object(raw)
    if parsed is None or not isinstance(parsed.get("incidents"), list):
        return {"incidents": [], "error": f"Inget giltigt JSON med incidenter: {raw[:200]}"}
    incidents = [
        _normalize_incident(item, window_text)
        for item in parsed["incidents"]
        if isinstance(item, dict)
    ]
    return {"incidents": incidents, "error": None}
