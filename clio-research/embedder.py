"""
embedder.py — Lokal embedding via Ollama (bge-m3, 1024 dims).

Används av relevance_filter.py och qdrant_indexer.py.
Ingen extern API-nyckel krävs — kräver att Ollama körs lokalt eller på servern.
"""

from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)

EMBEDDING_MODEL = "bge-m3"
VECTOR_SIZE = 1024
BATCH_SIZE = 32

_OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://localhost:11434")


def embed(texts: list[str]) -> list[list[float]]:
    """
    Embeddar en lista texter med Ollama bge-m3.
    Returnerar en lista av 1024-dimensionella vektorer.
    Kastar RuntimeError om Ollama inte svarar.
    """
    import ollama

    client = ollama.Client(host=_OLLAMA_HOST)
    all_vectors: list[list[float]] = []

    # Batchvis via /api/embed när klienten har det (snabbare för många textbitar);
    # annars, eller om batchen misslyckas, en text i taget som tidigare.
    if hasattr(client, "embed") and len(texts) > 1:
        try:
            for i in range(0, len(texts), BATCH_SIZE):
                resp = client.embed(model=EMBEDDING_MODEL, input=texts[i:i + BATCH_SIZE])
                all_vectors.extend(list(v) for v in resp["embeddings"])
            if len(all_vectors) == len(texts):
                return all_vectors
        except Exception as e:  # faller tillbaka till en i taget
            logger.info("Ollama batch-embedding misslyckades, en text i taget: %s", e)
        all_vectors = []

    for text in texts:
        try:
            resp = client.embeddings(model=EMBEDDING_MODEL, prompt=text)
            all_vectors.append(resp["embedding"])
        except Exception as e:
            raise RuntimeError(
                f"Ollama embedding misslyckades (host={_OLLAMA_HOST}, modell={EMBEDDING_MODEL}): {e}"
            ) from e

    return all_vectors
