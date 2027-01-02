"""qdrant_indexer.py — Indexerar rapport och ALLA relevanta källor i Qdrant vigil_research."""

from __future__ import annotations

import logging
import os
import uuid
from pathlib import Path

from embedder import embed, VECTOR_SIZE

logger = logging.getLogger(__name__)

COLLECTION_NAME = "vigil_research"
CHUNK_SIZE = 400
CACHE_SIMILARITY_THRESHOLD = 0.78
FULLTEXT_CHUNK_CHARS = 1500
FULLTEXT_BATCH = 64


def index_report(protocol: dict, sources: list[dict], report_path: Path, run_id: str) -> None:
    """
    Indexera rapport-chunks + ALLA relevanta källor i Qdrant.
    sources ska vara relevansfiltrerade (relevance_score finns).
    """
    client, PointStruct = _connect()
    if client is None:
        return

    chunks = []
    q_summary = protocol["question"]["natural_language"][:100]

    # Rapport-chunks
    if report_path and report_path.exists():
        report_text = report_path.read_text(encoding="utf-8")
        words = report_text.split()
        for i in range(0, len(words), CHUNK_SIZE):
            chunks.append({
                "text": " ".join(words[i:i + CHUNK_SIZE]),
                "payload": {
                    "type": "report_chunk",
                    "protocol_id": protocol["protocol_id"],
                    "run_id": run_id,
                    "question": q_summary,
                    "chunk_index": i // CHUNK_SIZE,
                    "date": protocol.get("created", ""),
                },
            })

    # Alla relevanta källobjekt (ej bara top-20)
    for src in sources:
        abstract = src.get("abstract") or ""
        title = src.get("title") or ""
        if not (abstract or title):
            continue
        text = f"{title}. {abstract}"[:600]
        chunks.append({
            "text": text,
            "payload": {
                "type": "source",
                "source_id": src.get("source_id", ""),
                "protocol_id": protocol["protocol_id"],
                "run_id": run_id,
                "question": q_summary,
                "title": title,
                "authors": src.get("authors", [])[:3],
                "year": src.get("year"),
                "region": src.get("region"),
                "database": src.get("database"),
                "doi": src.get("doi"),
                "fulltext_url": src.get("fulltext_url"),
                "credibility_score": src.get("credibility_score"),
                "relevance_score": src.get("relevance_score"),
                "date": protocol.get("created", ""),
            },
        })

    if report_path:
        try:
            index_fulltexts(client, PointStruct, protocol, sources, report_path.parent, run_id)
        except Exception as e:
            logger.warning("[qdrant_indexer] Fulltextindexeringen misslyckades: %s", e)

    if not chunks:
        logger.warning("[qdrant_indexer] Inga chunks att indexera")
        return

    try:
        vectors = embed([c["text"] for c in chunks])
    except Exception as e:
        logger.warning("[qdrant_indexer] Embedding misslyckades: %s", e)
        return

    points = [
        PointStruct(id=str(uuid.uuid4()), vector=v, payload=c["payload"])
        for c, v in zip(chunks, vectors)
    ]

    batch_size = 50
    indexed = 0
    for i in range(0, len(points), batch_size):
        try:
            client.upsert(collection_name=COLLECTION_NAME, points=points[i:i + batch_size])
            indexed += len(points[i:i + batch_size])
        except Exception as e:
            logger.warning("[qdrant_indexer] Upsert misslyckades (batch %d): %s", i, e)

    logger.info("[qdrant_indexer] Indexerade %d chunks (%d källobjekt + rapport) i %s",
                indexed, len(sources), COLLECTION_NAME)


def fulltext_points(protocol: dict, sources: list[dict], run_dir: Path, run_id: str) -> list[dict]:
    """Källornas sparade texter i bitar, utan litteraturlistan. Id:t bygger på källa och
    innehåll, så samma text i flera körningar blir en punkt."""
    import passage_selector as ps

    out = []
    for src in sources:
        text = ps.strip_references(ps.read_body(run_dir, src))
        source_id = src.get("source_id") or src.get("doi") or src.get("title") or ""
        for i, (start, end) in enumerate(ps.chunk_text(text, FULLTEXT_CHUNK_CHARS) if text else []):
            chunk = text[start:end].strip()
            if not chunk:
                continue
            out.append({
                "id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"fulltext:{source_id}:{chunk}")),
                "text": chunk,
                "payload": {
                    "type": "fulltext",
                    "source_id": src.get("source_id", ""),
                    "title": src.get("title") or "",
                    "year": src.get("year"),
                    "doi": src.get("doi"),
                    "url": src.get("url") or src.get("fulltext_url") or "",
                    "protocol_id": protocol.get("protocol_id", ""),
                    "run_id": run_id,
                    "chunk_index": i,
                    "text": chunk,
                },
            })
    return out


def index_fulltexts(client, PointStruct, protocol: dict, sources: list[dict], run_dir: Path, run_id: str,
                    embed_fn=None) -> int:
    """Lägg in de bitar som saknas. Returnerar antalet nya punkter."""
    embed_fn = embed_fn or embed
    items = list({p["id"]: p for p in fulltext_points(protocol, sources, Path(run_dir), run_id)}.values())
    added = 0
    for i in range(0, len(items), FULLTEXT_BATCH):
        batch = items[i:i + FULLTEXT_BATCH]
        have = {str(r.id) for r in client.retrieve(COLLECTION_NAME, ids=[p["id"] for p in batch],
                                                   with_payload=False, with_vectors=False)}
        new = [p for p in batch if p["id"] not in have]
        if not new:
            continue
        vectors = embed_fn([p["text"] for p in new])
        client.upsert(collection_name=COLLECTION_NAME, points=[
            PointStruct(id=p["id"], vector=v, payload=p["payload"]) for p, v in zip(new, vectors)])
        added += len(new)
    logger.info("[qdrant_indexer] Fulltext: %d nya av %d bitar (%s)", added, len(items), run_id)
    return added


def backfill_fulltexts(runs_dir: Path) -> None:
    """Fulltexterna från alla befintliga körkataloger. Kan köras om; det som finns hoppas över."""
    import source_model as sm

    client, PointStruct = _connect()
    if client is None:
        raise SystemExit("Qdrant ej tillgänglig")
    total = 0
    for run_dir in sorted(p for p in Path(runs_dir).iterdir() if (p / "01_sources.json").exists()):
        protocol_id = run_dir.name.rsplit("_", 2)[0]
        try:
            n = index_fulltexts(client, PointStruct, {"protocol_id": protocol_id},
                                sm.read_sources(run_dir), run_dir, run_dir.name)
        except Exception as e:
            print(f"{run_dir.name}: FEL {e}", flush=True)
            continue
        total += n
        print(f"{run_dir.name}: {n} nya bitar", flush=True)
    print(f"KLART: {total} nya bitar", flush=True)


def load_cached_sources(question: str, top_k: int = 30) -> list[dict]:
    """
    Hämta relevanta källobjekt från tidigare körningar.
    Returnerar lista av source-dicts markerade med from_cache=True.
    Anropas i fas 1 innan API-sökningar startar.
    """
    client, _ = _connect()
    if client is None:
        return []

    try:
        q_vector = embed([question])[0]
    except Exception as e:
        logger.warning("[qdrant_indexer] Cache-embedding misslyckades: %s", e)
        return []

    try:
        from qdrant_client.models import Filter, FieldCondition, MatchValue
        result = client.query_points(
            collection_name=COLLECTION_NAME,
            query=q_vector,
            limit=top_k,
            score_threshold=CACHE_SIMILARITY_THRESHOLD,
            query_filter=Filter(
                must=[FieldCondition(key="type", match=MatchValue(value="source"))]
            ),
        )
        hits = result.points
    except Exception as e:
        logger.warning("[qdrant_indexer] Cache-sökning misslyckades: %s", e)
        return []

    sources = []
    for hit in hits:
        p = hit.payload
        sources.append({
            "source_id": p.get("source_id", ""),
            "title": p.get("title", ""),
            "authors": p.get("authors", []),
            "year": p.get("year"),
            "region": p.get("region"),
            "database": p.get("database"),
            "doi": p.get("doi"),
            "fulltext_url": p.get("fulltext_url"),
            "credibility_score": p.get("credibility_score"),
            "relevance_score": round(hit.score, 4),
            "abstract": None,
            "phase_found": 0,
            "from_cache": True,
        })

    if sources:
        logger.info("[qdrant_indexer] Laddade %d cachade källor (sim >= %.2f)",
                    len(sources), CACHE_SIMILARITY_THRESHOLD)

    return sources


def _connect():
    """Returnerar (QdrantClient, PointStruct) eller (None, None) om ej tillgänglig."""
    try:
        from qdrant_client import QdrantClient
        from qdrant_client.models import Distance, VectorParams, PointStruct
    except ImportError:
        logger.warning("qdrant-client ej installerat")
        return None, None

    host = os.getenv("QDRANT_HOST", "localhost")
    port = int(os.getenv("QDRANT_PORT", "6333"))
    url = f"http://{host}:{port}"

    try:
        client = QdrantClient(url=url, check_compatibility=False)
        _ensure_collection(client, VectorParams, Distance)
        return client, PointStruct
    except Exception as e:
        logger.warning("Qdrant ej tillgänglig (%s): %s — indexering hoppas över", url, e)
        return None, None


def _ensure_collection(client, VectorParams, Distance) -> None:
    existing = [c.name for c in client.get_collections().collections]
    if COLLECTION_NAME not in existing:
        client.create_collection(
            collection_name=COLLECTION_NAME,
            vectors_config=VectorParams(size=VECTOR_SIZE, distance=Distance.COSINE),
        )
        logger.info("[qdrant_indexer] Skapade collection: %s", COLLECTION_NAME)




if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    backfill_fulltexts(Path(os.environ.get("CLIO_RESEARCH_RUNS_DIR") or Path.home() / "clio-research-runs"))
