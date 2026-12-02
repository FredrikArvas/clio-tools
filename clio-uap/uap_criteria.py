"""
clio-uap — uap_criteria.py
==========================
UAP-klassificeringens kriterier på ett ställe: promptdelen som beskriver
skalorna, och normaliseringen av modellsvaret till värden som passar
uap.encounter.

Delas av clio-vigil (classifiers/uap_classifier.py). uap_enrich.py och
clio-afu/afu_classify_docs.py har egna kopior av samma kriterier och ska
flyttas hit i ett senare steg (se clio-vigil/PLAN_uap_koppling_v1.0.md).

Ren modul utan beroenden — importeras via importlib från clio-vigil, eftersom
clio-uap har egna config.py/main.py som annars skuggar vigils.
"""

from __future__ import annotations

import json
import re

VALID_ENCOUNTER_CLASS = {"1", "2", "3", "4", "5"}
VALID_DISCOURSE_LEVEL = {"1", "2", "3", "4", "5"}
VALID_OFFICIAL_RESPONSE = {"A", "B", "C", "D", "E"}
VALID_ETH_ORIGIN = {"0", "1", "2", "3", "4", "5"}
VALID_INTELLIGENCE = {"0", "1", "2", "3"}

OBSERVABLE_FIELDS = (
    "obs_antigravity",
    "obs_instant_accel",
    "obs_hypersonic",
    "obs_low_observability",
    "obs_transmedium",
)

# Endast kriterietexten. Uppgiften (vad som ska returneras) lägger anroparen till.
CRITERIA_PROMPT = """\
--- ENCOUNTER CLASSIFICATION ---
encounter_class:
  "1" = Sighting (visual observation only)
  "2" = Close Encounter (interaction / witness or vehicle reacts)
  "3" = Physical Evidence (traces, photo, radar, measurements)
  "4" = Abduction / Contact (direct contact with non-human intelligence)
  "5" = Media / Cultural Reference (debate, historical, no new incident)

discourse_level (how publicly acknowledged is this phenomenon type):
  "1" = Fringe / Unknown
  "2" = Limited Public Awareness
  "3" = Active Public Debate
  "4" = Official Acknowledgement
  "5" = Confirmed / Declassified

official_response:
  "A" = No Response
  "B" = Denial
  "C" = Acknowledgement
  "D" = Investigation
  "E" = Confirmation

--- NON-HUMAN INTELLIGENCE HYPOTHESIS ---
The central question: Does this account contain EVIDENCE (not just claims or beliefs)
that non-human intelligence of non-Earth origin is currently present on Earth?

Score eth_origin and intelligence_indicator based ONLY on what is described as
observable in the text — physical behaviour, sensor data, traces, craft performance.
A witness CLAIMING abduction or contact is NOT evidence. Score what is DESCRIBED.

eth_origin (evidence strength for non-human, non-Earth origin):
  "0" = Explained — conventional explanation confirmed, or no anomaly described
  "1" = Unexplained, but no specific ETH indicators in the description
  "2" = Craft performance described beyond known human technology (speed, maneuver, silence)
  "3" = Physical evidence OR multi-witness OR official investigation described in text
  "4" = Multiple strong indicators: anomalous materials, physics-defying performance,
        and/or corroborated by independent sources described in the text
  "5" = Reserved — do NOT assign unless text contains explicit confirmation of non-human origin
        from an authoritative source (government document, scientific analysis, etc.)

IMPORTANT: eth=3 requires at least ONE of: physical traces, radar confirmation, multiple
independent witnesses, or official documented investigation — described in the text.
eth=4-5 must NOT be assigned based solely on a witness claiming contact or abduction.

intelligence_indicator (evidence of intentional non-human intelligence):
  "0" = No indicators of intelligence — random or unexplained movement only
  "1" = Structured or controlled movement suggesting artificial (not necessarily non-human) origin
  "2" = Object demonstrably REACTS to the witness — changes course, approaches, responds
        (must be described as reaction, not coincidence)
  "3" = Described physical interaction, communication attempt, or crew/occupants directly observed
        (witness claim alone is insufficient — the interaction must be described in detail)

--- PENTAGON FIVE OBSERVABLES (AARO) ---
Score each as true/false based on whether the account describes it:
  obs_antigravity     : Levitates or moves without apparent propulsion, wings or control surfaces
  obs_instant_accel   : Sudden acceleration or direction change impossible for known craft
  obs_hypersonic      : Extreme speed without sonic boom, heat signature or visible exhaust
  obs_low_observability: Appears/disappears, evades radar, or exhibits stealth characteristics
  obs_transmedium     : Moves between air, water and/or space without transition effects
"""


def parse_json_object(raw: str) -> dict | None:
    """Tolkar svaret som JSON-objekt, eller det första {...}-blocket i det."""
    for candidate in (raw, *re.findall(r"\{.*\}", raw or "", re.DOTALL)):
        try:
            parsed = json.loads(candidate)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def _selection(value, valid: set[str]):
    """Giltigt selection-värde som sträng, annars False (så Odoo lämnar fältet tomt)."""
    text = str(value).strip() if value is not None else ""
    return text if text in valid else False


def normalize_classification(raw: dict) -> dict:
    """
    Begränsar klassificeringsfälten till värden som uap.encounter accepterar.

    Ogiltiga selection-värden blir False, observables blir bool. Okända
    nycklar i `raw` följer inte med.
    """
    result = {
        "encounter_class":        _selection(raw.get("encounter_class"), VALID_ENCOUNTER_CLASS),
        "discourse_level":        _selection(raw.get("discourse_level"), VALID_DISCOURSE_LEVEL),
        "official_response":      _selection(raw.get("official_response"), VALID_OFFICIAL_RESPONSE),
        "eth_origin":             _selection(raw.get("eth_origin"), VALID_ETH_ORIGIN),
        "intelligence_indicator": _selection(raw.get("intelligence_indicator"), VALID_INTELLIGENCE),
    }
    for field in OBSERVABLE_FIELDS:
        value = raw.get(field)
        # `1 in (True, ...)` är sant i Python — jämför med `is` för riktiga bool
        result[field] = value is True or value in ("true", "True")
    return result
