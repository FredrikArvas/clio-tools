"""
clio-vigil — classifiers/uap_extractor.py
==========================================
Hittar incidenter i en vigil-post. Två pass så att Sonnet-kvoten räcker:

  Pass 1 (lokal Ollama, gratis): transkriptet delas i bitar; varje bit får
         ja/nej på "berättar någon en konkret UAP-incident här?".
  Pass 2 (Sonnet, uap_classifier.classify_window): bara fönster runt de
         flaggade bitarna skickas vidare och klassas.

Textposter (RSS utan ljud) är korta och går direkt till pass 2.
Positionerna (sekunder) kommer från transkriptets segment, så varje incident
kan länkas tillbaka till rätt ställe i podden.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from classifiers import uap_classifier

logger = logging.getLogger(__name__)

LOCAL_MODEL = os.getenv("LOCAL_MODEL", "qwen2.5:3b")
OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://localhost:11434")
OLLAMA_TIMEOUT_SECONDS = 120.0

CHUNK_CHARS = 6_000          # ryms i qwen2.5:3b:s 4096-token fönster med prompt
CONTEXT_CHUNKS = 1           # bitar före/efter en flaggad bit som följer med till Sonnet
MIN_SEGMENT_DEDUP_SECONDS = 60

_LINE_PATTERN = re.compile(r"^\[(\d{1,2}):(\d{2}):(\d{2})\]\s*(.*)$")

_SCREEN_PROMPT = """\
You screen podcast transcripts for UAP/UFO material. Answer with JSON only:
{"has_account": true|false}
Answer true if someone in the excerpt describes a SPECIFIC personal experience or case
(a sighting, encounter, abduction or contact: what happened, where or when), told by the
person who experienced it or by a named witness. Answer false for general discussion,
opinions, news, advertising or intros."""


class ExtractionError(RuntimeError):
    """Pass 1 kunde inte köras (lokal modell nere). Posten väntar till nästa körning."""


@dataclass
class Chunk:
    start_seconds: int
    text: str


# ---------------------------------------------------------------------------
# Transkript → bitar
# ---------------------------------------------------------------------------

def _format_marker(seconds: float) -> str:
    total = int(seconds)
    return f"[{total // 3600:02d}:{(total % 3600) // 60:02d}:{total % 60:02d}]"


def _segments_from_lines(raw: str) -> list[dict]:
    """Text med '[hh:mm:ss] text'-rader → segment. Rader utan tidsstämpel hör till föregående."""
    segments: list[dict] = []
    for line in raw.splitlines():
        match = _LINE_PATTERN.match(line.strip())
        if match:
            hours, minutes, seconds, text = match.groups()
            start = int(hours) * 3600 + int(minutes) * 60 + int(seconds)
            segments.append({"start": start, "text": text})
        elif line.strip() and segments:
            segments[-1]["text"] += " " + line.strip()
        elif line.strip():
            segments.append({"start": 0, "text": line.strip()})
    return segments


def load_segments(transcript_path: str) -> list[dict]:
    """Segment [{start, text}] ur transkriptfilen (JSON-lista eller tidsstämplad text)."""
    path = Path(transcript_path)
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        raise ValueError(f"Tom transkriptfil: {path}")
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return _segments_from_lines(raw)
    if isinstance(parsed, list):
        return [s for s in parsed if isinstance(s, dict) and s.get("text")]
    raise ValueError(f"Oväntat transkriptformat: {path}")


def build_chunks(segments: list[dict], max_chars: int = CHUNK_CHARS) -> list[Chunk]:
    """Slår ihop segment till bitar om högst max_chars, med tidsstämpel på varje rad."""
    chunks: list[Chunk] = []
    lines: list[str] = []
    size = 0
    chunk_start = 0
    for segment in segments:
        line = f"{_format_marker(segment.get('start', 0))} {segment['text'].strip()}"
        if lines and size + len(line) > max_chars:
            chunks.append(Chunk(chunk_start, "\n".join(lines)))
            lines, size = [], 0
        if not lines:
            chunk_start = int(segment.get("start", 0))
        lines.append(line)
        size += len(line) + 1
    if lines:
        chunks.append(Chunk(chunk_start, "\n".join(lines)))
    return chunks


# ---------------------------------------------------------------------------
# Pass 1 — lokal screening
# ---------------------------------------------------------------------------

def ollama_call(system_prompt: str, user_message: str) -> Optional[str]:
    """Ett Ollama-anrop i JSON-läge. None om Ollama inte svarar."""
    try:
        import httpx
        response = httpx.post(
            f"{OLLAMA_HOST}/api/chat",
            json={
                "model": LOCAL_MODEL,
                "format": "json",
                "stream": False,
                "options": {"num_predict": 40, "temperature": 0},
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_message},
                ],
            },
            timeout=OLLAMA_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        return response.json()["message"]["content"].strip()
    except Exception as exc:
        logger.error("Ollama-fel i UAP-screening: %s", exc)
        return None


def screen_chunks(chunks: list[Chunk], local_call: Callable = ollama_call) -> list[bool]:
    """Ja/nej per bit. Otolkbart svar räknas som ja (Sonnet avgör), Ollama nere avbryter."""
    criteria = uap_classifier.load_criteria()
    flags: list[bool] = []
    for chunk in chunks:
        raw = local_call(_SCREEN_PROMPT, chunk.text)
        if raw is None:
            raise ExtractionError("Lokal modell (Ollama) svarar inte")
        parsed = criteria.parse_json_object(raw)
        if parsed is None or "has_account" not in parsed:
            logger.warning("Otolkbart screeningsvar, släpper vidare till Sonnet: %r", raw[:80])
            flags.append(True)
        else:
            flags.append(parsed["has_account"] is True)
    return flags


def build_windows(chunks: list[Chunk], flags: list[bool]) -> list[str]:
    """Flaggade bitar + CONTEXT_CHUNKS åt vardera håll, hopslagna och delade till MAX_WINDOW_CHARS."""
    keep: set[int] = set()
    for index, flagged in enumerate(flags):
        if flagged:
            keep.update(range(max(0, index - CONTEXT_CHUNKS),
                              min(len(chunks), index + CONTEXT_CHUNKS + 1)))
    windows: list[str] = []
    current: list[str] = []
    size = 0
    previous = None
    for index in sorted(keep):
        text = chunks[index].text
        is_break = previous is not None and index != previous + 1
        if current and (is_break or size + len(text) > uap_classifier.MAX_WINDOW_CHARS):
            windows.append("\n".join(current))
            current, size = [], 0
        current.append(text)
        size += len(text) + 1
        previous = index
    if current:
        windows.append("\n".join(current))
    return windows


# ---------------------------------------------------------------------------
# Hela posten
# ---------------------------------------------------------------------------

def _dedupe(incidents: list[dict]) -> list[dict]:
    """Samma berättare med start inom en minut räknas som samma incident."""
    kept: list[dict] = []
    for incident in incidents:
        start = incident["start_seconds"]
        duplicate = start is not None and any(
            other["start_seconds"] is not None
            and other["speaker"] == incident["speaker"]
            and abs(other["start_seconds"] - start) < MIN_SEGMENT_DEDUP_SECONDS
            for other in kept
        )
        if not duplicate:
            kept.append(incident)
    return kept


def text_window(title: str, description: str) -> str:
    return f"{title}\n\n{description}".strip()


def extract_incidents(
    title: str,
    *,
    transcript_path: Optional[str] = None,
    description: str = "",
    local_call: Callable = ollama_call,
    classify: Callable = uap_classifier.classify_window,
) -> dict:
    """
    Hitta och klassa incidenter i en post.

    Returns:
        {"incidents": [alla klassade], "candidates": [de som blir encounters],
         "windows": antal fönster till Sonnet, "errors": antal otolkbara svar}

    Raises:
        ExtractionError: Ollama nere (pass 1).
        claude_backend.SubscriptionLimitError, RuntimeError: se classify_window.
    """
    if transcript_path:
        chunks = build_chunks(load_segments(transcript_path))
        windows = build_windows(chunks, screen_chunks(chunks, local_call))
    else:
        windows = [text_window(title, description)]

    found: list[dict] = []
    errors = 0
    for window in windows:
        result = classify(title, window)
        if result["error"]:
            logger.warning("Klassificeringsvarning: %s", result["error"])
            errors += 1
        found.extend(result["incidents"])

    found = _dedupe(found)
    return {
        "incidents": found,
        "candidates": [i for i in found if i["is_candidate"]],
        "windows": len(windows),
        "errors": errors,
    }
