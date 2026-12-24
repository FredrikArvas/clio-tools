"""
passage_selector.py
Väljer vad analytikern och granskaren får läsa ur fulltexterna i `kallor/`.

Problemet: hela texterna sparas, men tidigare fick analytikern bara `fetch.excerpt`
(≤ 8 000 tecken, huvud + slut) inom 240 000 tecken totalt. Opus 5.5 har 1M tokens
kontext (≈ 2,5M tecken), så nu ryms de flesta texter hela. När en text inte ryms väljs
utdrag per delfråga:

    1. Texten delas i bitar (~1 500 tecken, styckesgränser, litteraturlistan bort).
    2. Varje bit poängsätts mot huvudfrågan och varje delfråga. Standard: bge-m3 via
       Ollama (cosinus). Går inbäddningen inte att köra används en deterministisk
       lexikal poäng (termöverlapp, idf-viktad) – samma urval varje gång.
    3. Början (sammanfattning, inledning) och slutsatsavsnittet tas alltid med. Sedan
       turas frågorna om att välja sin bästa återstående bit tills källans andel är fylld.
    4. Bitarna visas i textordning med markering av vad som utelämnats och vilken
       delfråga biten valdes för.

Budgeten fördelas mellan källorna efter roll (direkt 3, analogi 1,5, bakgrund 1) och
längd: en kort text får aldrig mer än den behöver, och överskottet går vidare
("vattenfyllning"). Urvalet sparas i körkatalogen (`02_passages.json`), så att
revisioner och granskaren använder samma utdrag och inbäddningen görs en gång.

Usage:
    from passage_selector import select_for_sources, render_text_block
    sel = select_for_sources(run_dir, sources, queries, budget=1_000_000)
    block = render_text_block(sel[n])

Inga nätverksanrop utom Ollama (lokalt på servern). `embed_fn` kan bytas ut i tester.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

# ── Configuration ─────────────────────────────────────────────────────────────

__version__ = "1.0.0"

CACHE_FILE = "02_passages.json"
CHUNK_CHARS = 1500
MIN_CHUNK_CHARS = 300
HEAD_CHARS = 2500                 # början (sammanfattning/inledning) tas alltid med
CLOSING_CHARS = 2500              # slutsatsavsnittet tas alltid med när det hittas
MAX_EMBED_CHUNKS = 60             # längre texter förgallras lexikalt (GTX 1050 Ti: ~1 s per bit)
ROLE_WEIGHT = {"direkt": 3.0, "analogi": 1.5, "bakgrund": 1.0}
DEFAULT_WEIGHT = 1.0

METHOD_EMBED = "bge-m3"
METHOD_LEXICAL = "lexikal"
MODE_FULL = "hela texten"
MODE_EXCERPT = "utdrag"

_REFERENCES_RE = re.compile(
    r"^\s*(?:#+\s*)?(?:\d+\.?\s*)?(references|bibliography|literature cited|works cited|"
    r"referenser|litteratur(?:förteckning|lista)?|källförteckning|литература|"
    r"список литературы|参考文献|références|literaturverzeichnis|bibliografía)\s*:?\s*$",
    re.IGNORECASE | re.MULTILINE)
_CLOSING_RE = re.compile(
    r"^\s*(?:#+\s*)?(?:\d+\.?\s*)?(conclusions?|concluding remarks|discussion|summary|"
    r"slutsats(?:er)?|diskussion|sammanfattning|заключение|выводы|結論|まとめ|conclusion générale)"
    r"\b[^\n]{0,40}$",
    re.IGNORECASE | re.MULTILINE)
_TOKEN_RE = re.compile(r"[^\W\d_]{3,}", re.UNICODE)
_STOP = frozenset("""
the and for are was were with that this from have has had not but can its into than then
they their there these those which while what when where who whom will would could should
been being also such more most other some any each only over under between about after
before during upon within without among however therefore thus our your his her she him
och att det som för med den har inte till var ett vid kan ska från eller men vad hur när
där här finns även andra detta dessa samt mot under över efter innan utan mellan om
""".split())

log = logging.getLogger(__name__)


@dataclass
class Passage:
    start: int
    end: int
    text: str
    reason: str                   # "början", "slutsats", "huvudfrågan", "delfråga B" …
    score: float | None = None


@dataclass
class Selection:
    n: int
    mode: str                     # MODE_FULL eller MODE_EXCERPT
    method: str | None            # METHOD_EMBED, METHOD_LEXICAL eller None (hela texten)
    total_chars: int
    shown_chars: int
    passages: list[Passage] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Selection":
        data = dict(data)
        data["passages"] = [Passage(**p) for p in data.get("passages") or []]
        return cls(**data)


# ── Text ──────────────────────────────────────────────────────────────────────

def read_body(run_dir: Path, src: dict) -> str:
    """Källans sparade text utan rubrikhuvudet som fulltext_fetcher skriver. Tom sträng
    om filen saknas."""
    path = src.get("text_path")
    if not path:
        return ""
    file = Path(run_dir) / path
    if not file.exists():
        return ""
    text = file.read_text(encoding="utf-8", errors="replace")
    if text.startswith("# [") and "\n---\n" in text[:2000]:
        text = text.split("\n---\n", 1)[1]
    return text.strip()


def strip_references(text: str) -> str:
    """Skär bort litteraturlistan när rubriken står efter 40 % av texten."""
    refs = [m for m in _REFERENCES_RE.finditer(text) if m.start() > len(text) * 0.4]
    return text[:refs[-1].start()].rstrip() if refs else text


def chunk_text(text: str, size: int = CHUNK_CHARS) -> list[tuple[int, int]]:
    """Dela texten i bitar om ungefär `size` tecken, helst vid stycke- eller radbrytning.
    Returnerar (start, slut)-par som täcker hela texten utan överlapp."""
    spans: list[tuple[int, int]] = []
    pos, n = 0, len(text)
    while pos < n:
        end = min(n, pos + size)
        if end < n:
            window = text[pos + size // 2:end]
            for sep in ("\n\n", "\n", ". "):
                cut = window.rfind(sep)
                if cut != -1:
                    end = pos + size // 2 + cut + len(sep)
                    break
        if n - end < MIN_CHUNK_CHARS:
            end = n
        spans.append((pos, end))
        pos = end
    return spans


def tokens(text: str) -> list[str]:
    return [t for t in (m.group(0).lower() for m in _TOKEN_RE.finditer(text)) if t not in _STOP]


# ── Poäng ─────────────────────────────────────────────────────────────────────

def lexical_scores(chunks: list[str], queries: list[str]) -> list[list[float]]:
    """Deterministisk reserv: idf-viktad termöverlapp mellan fråga och bit, normerad med
    bitens längd. Returnerar [fråga][bit]."""
    chunk_tokens = [Counter(tokens(c)) for c in chunks]
    df = Counter(t for ct in chunk_tokens for t in ct)
    total = len(chunks) or 1
    out = []
    for q in queries:
        q_terms = set(tokens(q))
        row = []
        for ct in chunk_tokens:
            score = sum(math.log(1 + total / df[t]) * (1 + math.log(ct[t])) for t in q_terms if ct.get(t))
            length = sum(ct.values()) or 1
            row.append(score / math.sqrt(length))
        out.append(row)
    return out


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def embedding_scores(chunks: list[str], query_vectors: list[list[float]],
                     embed_fn: Callable) -> list[list[float]]:
    vectors = embed_fn(chunks)
    if len(vectors) != len(chunks):
        raise RuntimeError("inbäddningen gav fel antal vektorer")
    return [[_cosine(qv, cv) for cv in vectors] for qv in query_vectors]


def default_embed() -> Callable | None:
    """Ollama bge-m3, eller None när det är avstängt (CLIO_RESEARCH_EMBED=0)."""
    if os.environ.get("CLIO_RESEARCH_EMBED", "1") == "0":
        return None
    try:
        from embedder import embed
    except ImportError:
        return None
    return embed


# ── Urval för en källa ────────────────────────────────────────────────────────

def query_labels(queries: list[str]) -> list[str]:
    """Första frågan är huvudfrågan, resten delfrågor A, B, C …"""
    return ["huvudfrågan"] + [f"delfråga {chr(65 + i)}" for i in range(len(queries) - 1)]


def _closing_span(text: str, spans: list[tuple[int, int]], head_end: int) -> int | None:
    marks = [m.start() for m in _CLOSING_RE.finditer(text) if m.start() >= head_end]
    if not marks:
        return None
    start = marks[-1]
    return next((i for i, (s, e) in enumerate(spans) if s <= start < e), None)


def select_passages(n: int, text: str, queries: list[str], allowance: int,
                    embed_fn: Callable | None = None, query_vectors: list | None = None) -> Selection:
    """Urvalet för en text inom `allowance` tecken."""
    text = strip_references(text)
    total = len(text)
    if total <= allowance:
        return Selection(n, MODE_FULL, None, total, total, [Passage(0, total, text, "hela texten")])

    spans = chunk_text(text)
    chunks = [text[s:e] for s, e in spans]
    labels = query_labels(queries)
    chosen: dict[int, Passage] = {}
    used = 0

    def take(i: int, reason: str, score: float | None = None, limit: int | None = None) -> bool:
        nonlocal used
        if i in chosen:
            return False
        s, e = spans[i]
        if limit is not None:
            e = min(e, s + limit)
        if used + (e - s) > allowance:
            return False
        chosen[i] = Passage(s, e, text[s:e], reason, None if score is None else round(score, 4))
        used += e - s
        return True

    # Början: sammanfattning och inledning.
    head_end = 0
    for i, (s, e) in enumerate(spans):
        if s >= HEAD_CHARS or not take(i, "början"):
            break
        head_end = e
    closing = _closing_span(text, spans, head_end)
    if closing is not None:
        take(closing, "slutsats")

    method = METHOD_LEXICAL
    scores = lexical_scores(chunks, queries)
    if embed_fn is not None and query_vectors is not None:
        candidates = _prefilter(scores, MAX_EMBED_CHUNKS)
        try:
            sub = embedding_scores([chunks[i] for i in candidates], query_vectors, embed_fn)
            scores = [[-1.0] * len(chunks) for _ in queries]
            for qi, row in enumerate(sub):
                for ci, value in zip(candidates, row):
                    scores[qi][ci] = value
            method = METHOD_EMBED
        except Exception as exc:                          # Ollama nere: lexikal reserv
            log.warning("[passager] inbäddning misslyckades för k%02d, lexikal reserv: %s", n, exc)

    rankings = [sorted(range(len(chunks)), key=lambda i, r=row: (-r[i], i)) for row in scores]
    positions = [0] * len(queries)
    progress = True
    while progress:
        progress = False
        for qi, ranking in enumerate(rankings):
            while positions[qi] < len(ranking):
                i = ranking[positions[qi]]
                positions[qi] += 1
                if i in chosen:
                    continue
                if take(i, labels[qi], scores[qi][i]):
                    progress = True
                break
        if allowance - used < MIN_CHUNK_CHARS:
            break

    passages = [chosen[i] for i in sorted(chosen)]
    return Selection(n, MODE_EXCERPT, method, total, sum(p.end - p.start for p in passages), passages)


def _prefilter(scores: list[list[float]], limit: int) -> list[int]:
    """Bitar att bädda in: alla om de är få, annars de lexikalt bästa per fråga i tur och ordning."""
    count = len(scores[0]) if scores else 0
    if count <= limit:
        return list(range(count))
    ranked = [sorted(range(count), key=lambda i, r=row: (-r[i], i)) for row in scores]
    picked: list[int] = []
    seen: set[int] = set()
    depth = 0
    while len(picked) < limit and depth < count:
        for ranking in ranked:
            i = ranking[depth]
            if i not in seen and len(picked) < limit:
                seen.add(i)
                picked.append(i)
        depth += 1
    return sorted(picked)


# ── Budget över källorna ──────────────────────────────────────────────────────

def allocate(demands: dict[int, int], weights: dict[int, float], budget: int) -> dict[int, int]:
    """Vattenfyllning: varje källa får sin viktade andel, men aldrig mer än den behöver;
    överskottet fördelas om tills budgeten är slut eller alla är nöjda."""
    alloc = {n: 0 for n in demands}
    open_ = {n for n, d in demands.items() if d > 0}
    left = budget
    while open_ and left > 0:
        weight_sum = sum(weights.get(n, DEFAULT_WEIGHT) for n in open_)
        given = 0
        for n in sorted(open_):
            share = int(left * weights.get(n, DEFAULT_WEIGHT) / weight_sum)
            add = min(share, demands[n] - alloc[n])
            alloc[n] += add
            given += add
        open_ = {n for n in open_ if alloc[n] < demands[n]}
        left -= given
        if given == 0:
            break
    return alloc


def _cache_key(queries: list[str], budget: int) -> str:
    raw = json.dumps({"q": queries, "b": budget, "v": __version__}, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def select_for_sources(run_dir: Path, sources: list[dict], queries: list[str], budget: int,
                       embed_fn: Callable | None = "default", cache_name: str = CACHE_FILE,
                       weights: dict[int, float] | None = None) -> dict[int, Selection]:
    """Urval för alla källor med sparad text. Returnerar {n: Selection}.

    Cachen gäller per källa så länge frågorna, budgeten och källans tilldelning är desamma;
    tillkommer källor (motbevisvarvet) räknas bara de som ändrats om."""
    run_dir = Path(run_dir)
    if embed_fn == "default":
        embed_fn = default_embed()
    texts = {s["n"]: read_body(run_dir, s) for s in sources if s.get("text_path")}
    texts = {n: t for n, t in texts.items() if t}
    if not texts:
        return {}
    demands = {n: len(strip_references(t)) for n, t in texts.items()}
    if weights is None:
        by_n = {s["n"]: s for s in sources}
        weights = {n: ROLE_WEIGHT.get(((by_n[n].get("relevance") or {}).get("role")), DEFAULT_WEIGHT)
                   for n in texts}
    alloc = allocate(demands, weights, budget)

    cache_path = run_dir / cache_name
    key = _cache_key(queries, budget)
    cache = {}
    if cache_path.exists():
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            if data.get("key") == key:
                cache = data.get("sources") or {}
        except (json.JSONDecodeError, OSError):
            cache = {}

    query_vectors = None
    out: dict[int, Selection] = {}
    for n in sorted(texts):
        hit = cache.get(str(n))
        if hit and hit.get("allowance") == alloc[n] and hit.get("total") == demands[n]:
            out[n] = Selection.from_dict(hit["selection"])
            continue
        if embed_fn is not None and query_vectors is None and demands[n] > alloc[n]:
            try:
                query_vectors = embed_fn(queries)
            except Exception as exc:
                log.warning("[passager] frågorna kunde inte bäddas in, lexikal reserv: %s", exc)
                embed_fn = None
        out[n] = select_passages(n, texts[n], queries, alloc[n], embed_fn, query_vectors)
        cache[str(n)] = {"allowance": alloc[n], "total": demands[n], "selection": out[n].to_dict()}

    tmp = cache_path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"key": key, "budget": budget, "queries": queries, "sources": cache},
                              ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, cache_path)
    full = sum(1 for s in out.values() if s.mode == MODE_FULL)
    log.info("[passager] %d texter: %d hela, %d utdrag, %d av %d tecken visas", len(out), full,
             len(out) - full, sum(s.shown_chars for s in out.values()), sum(demands.values()))
    return out


# ── Återgivning i prompten ────────────────────────────────────────────────────

def render_text_block(sel: Selection, open_tag: str = "<<<TEXT", close_tag: str = "TEXT>>>") -> str:
    """Texten i prompten, med tydlig märkning av om det är hela texten eller utdrag."""
    if sel.mode == MODE_FULL:
        head = f"HELA TEXTEN ({sel.total_chars} tecken, litteraturlistan borttagen):"
        return "\n".join([head, open_tag, sel.passages[0].text if sel.passages else "", close_tag])
    how = "likhet med bge-m3" if sel.method == METHOD_EMBED else "lexikal matchning"
    head = (f"UTDRAG ur fulltexten: {sel.shown_chars} av {sel.total_chars} tecken "
            f"({round(100 * sel.shown_chars / max(1, sel.total_chars))} %), valda per delfråga med {how}. "
            "Det som inte visas har du inte läst; dra inga slutsatser om vad källan saknar.")
    parts = [head, open_tag]
    pos = 0
    for p in sel.passages:
        if p.start > pos:
            parts.append(f"[… {p.start - pos} tecken utelämnade …]")
        parts.append(f"[§ tecken {p.start}–{p.end}, vald för: {p.reason}]")
        parts.append(p.text.strip())
        pos = p.end
    if pos < sel.total_chars:
        parts.append(f"[… {sel.total_chars - pos} tecken utelämnade …]")
    parts.append(close_tag)
    return "\n".join(parts)


def best_passage(text: str, queries: list[str], chars: int) -> str:
    """Den lexikalt bästa biten mot frågorna (för insamlarens korta underlag). Deterministisk."""
    text = strip_references(text)
    if len(text) <= chars:
        return text
    spans = chunk_text(text, size=max(MIN_CHUNK_CHARS, chars))
    chunks = [text[s:e] for s, e in spans]
    scores = lexical_scores(chunks, queries)
    combined = [sum(row[i] for row in scores) for i in range(len(chunks))]
    best = max(range(len(chunks)), key=lambda i: (combined[i], -i))
    return chunks[best][:chars]
