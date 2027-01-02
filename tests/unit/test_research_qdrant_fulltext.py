import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "clio-research"))

import qdrant_indexer as qi  # noqa: E402


class Client:
    def __init__(self):
        self.points = {}

    def retrieve(self, name, ids, **kw):
        return [SimpleNamespace(id=i) for i in ids if i in self.points]

    def upsert(self, collection_name, points):
        self.points.update({p.id: p.payload for p in points})


def test_fulltext_indexed_once_with_text_in_payload(tmp_path):
    (tmp_path / "k1.md").write_text("Ett stycke om ljusfenomen. " * 200, encoding="utf-8")
    sources = [{"source_id": "s1", "title": "T", "text_path": "k1.md"}, {"source_id": "s2", "title": "utan text"}]
    client, calls = Client(), []

    def embed(texts):
        calls.extend(texts)
        return [[0.0]] * len(texts)

    args = (client, SimpleNamespace, {"protocol_id": "p"}, sources, tmp_path, "r")
    added = qi.index_fulltexts(*args, embed_fn=embed)
    assert added == len(client.points) > 0
    payload = next(iter(client.points.values()))
    assert payload["type"] == "fulltext" and payload["text"] and payload["source_id"] == "s1"
    assert qi.index_fulltexts(*args, embed_fn=embed) == 0 and len(calls) == added
