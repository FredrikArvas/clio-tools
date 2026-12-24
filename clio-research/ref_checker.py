"""
ref_checker.py
S3a i research-pipeline v2: deterministisk referenskontroll före granskaren
(PLAN_research_pipeline_v2.md avsnitt 4.2). Kod hittar påhittade källor bättre än en modell.

Kontroller:
    K1 [n] i brödtexten finns i källförteckningen                     MÅSTE
    K2 varje post i källförteckningen citeras i texten                 MÅSTE
    K3 varje [n] (text, källförteckning, register) finns i 01_sources  MÅSTE
    K4 källförteckningens DOI/URL stämmer med 01_sources.json          MÅSTE
    K5 DOI finns i CrossRef eller DataCite                             BÖR (404) / noteras (nätfel)
    K6 CrossRef-titeln liknar titeln i underlaget                      BÖR
    K7 URL svarar 200/3xx; 403/401/429 noteras men avvisas inte        BÖR (404/410/5xx, DNS)
    K8 bärande påstående (belagt) vilar bara på källor utan läsbar text MÅSTE

Ett MÅSTE ger REVISE (revision i S2). Nätverksfel räknas aldrig som MÅSTE: kontrollen
får inte stoppa en körning för att CrossRef eller en utgivare är nere.

Usage:
    from ref_checker import check
    result = check(run_dir, markdown, sources, claims, version=1)   # → 03_refcheck_v1.md/.json

Allt nät går via `http` (requests-liknande `head`/`get`), som byts ut i testerna.
"""

from __future__ import annotations

import json
import logging
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).parent))

import report_lint as rl  # noqa: E402
from contact import redact  # noqa: E402

# ── Configuration ─────────────────────────────────────────────────────────────

__version__ = "1.0.0"

CROSSREF_WORK = "https://api.crossref.org/works/"
DATACITE_DOI = "https://api.datacite.org/dois/"
TIMEOUT_S = 20
WORKERS = 8                     # URL-kontroller (olika värdar)
DOI_WORKERS = 2                 # CrossRef svarar 429 vid fler samtidiga anrop (provkörning 2026-12-24)
RETRIES = 3
TITLE_SIMILARITY_MIN = 0.6
URL_CACHE = "03_urlcache.json"
NOTED_STATUSES = (401, 403, 405, 406, 429)     # utgivare som nekar robotar: noteras, avvisas inte
UNREADABLE = ("bara titel", "ej åtkomlig")
USER_AGENT = "clio-research-refcheck/1.0 (+https://arvas.international)"

MUST, SHOULD = rl.MUST, rl.SHOULD
_DOI_IN_ENTRY = re.compile(r"https?://doi\.org/(\S+?)\.?(?:\s|$)")
_URL_IN_ENTRY = re.compile(r"(https?://\S+?)\.?(?:\s|$)")

log = logging.getLogger(__name__)


@dataclass
class RefcheckResult:
    version: int
    findings: list[rl.Finding] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    checked: dict = field(default_factory=dict)

    @property
    def must(self) -> list[rl.Finding]:
        return [f for f in self.findings if f.level == MUST]

    @property
    def should(self) -> list[rl.Finding]:
        return [f for f in self.findings if f.level == SHOULD]

    @property
    def status(self) -> str:
        return "REVISE" if self.must else "PASS"

    def requirements(self) -> list[str]:
        return [f.as_requirement() for f in self.must + self.should]

    def to_dict(self) -> dict:
        return {"version": self.version, "status": self.status, "must": len(self.must),
                "should": len(self.should), "requirements": self.requirements(),
                "notes": self.notes, "checked": self.checked}

    def to_markdown(self) -> str:
        lines = [f"# Referenskontroll, utkast {self.version}", "",
                 f"Status: {self.status}. MÅSTE: {len(self.must)}. BÖR: {len(self.should)}.", "",
                 "Kontrollerat: " + ", ".join(f"{k} {v}" for k, v in self.checked.items()) + ".", ""]
        for title, items in (("MÅSTE", self.must), ("BÖR", self.should)):
            lines += [f"## {title}", ""]
            if not items:
                lines += ["Inga fynd.", ""]
                continue
            lines += ["| Kontroll | Plats | Åtgärd |", "|---|---|---|"]
            lines += [f"| {rl._cell(f.rule)} | {rl._cell(f.place)} | {rl._cell(f.action)} |" for f in items]
            lines.append("")
        if self.notes:
            lines += ["## Noterat (inte fel)", ""] + [f"- {n}" for n in self.notes] + [""]
        return redact("\n".join(lines))


# ── Nät ───────────────────────────────────────────────────────────────────────

class Http:
    """Tunn wrapper runt requests. Kastar aldrig; returnerar (status, json|None, fel)."""

    def __init__(self, session=None):
        import requests
        self.requests = requests
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT

    def status(self, url: str) -> tuple[int | None, str | None]:
        try:
            r = self.session.head(url, allow_redirects=True, timeout=TIMEOUT_S)
            if r.status_code in (405, 403, 400) or r.status_code >= 500:
                r = self.session.get(url, allow_redirects=True, timeout=TIMEOUT_S, stream=True)
                r.close()
            return r.status_code, None
        except self.requests.RequestException as exc:
            return None, type(exc).__name__

    def crossref(self, doi: str) -> tuple[int | None, dict | None, str | None]:
        """Metadata för en DOI: CrossRef först, DataCite som reserv (Zenodo, OSF, figshare och
        många preprints registreras där och finns inte i CrossRef). 429 → kort paus och nytt
        försök (högst RETRIES gånger), annars inga omförsök."""
        from connectors.crossref import _headers
        status, item, error = self._get_json(CROSSREF_WORK + doi, _headers())   # adressen i huvudet
        if status == 200 and item is not None:
            return 200, item.get("message"), None
        if status == 404:
            d_status, d_item, d_error = self._get_json(DATACITE_DOI + doi, {"User-Agent": USER_AGENT})
            if d_status == 200 and d_item:
                attrs = ((d_item.get("data") or {}).get("attributes") or {})
                titles = [t.get("title") for t in attrs.get("titles") or [] if isinstance(t, dict)]
                return 200, {"title": titles[:1], "registry": "datacite"}, None
        return status, None, error

    def _get_json(self, url: str, headers: dict) -> tuple[int | None, dict | None, str | None]:
        for attempt in range(RETRIES + 1):
            try:
                r = self.session.get(url, headers=headers, timeout=TIMEOUT_S)
            except self.requests.RequestException as exc:
                return None, None, type(exc).__name__
            if r.status_code == 429 and attempt < RETRIES:
                wait = r.headers.get("Retry-After", "")
                time.sleep(min(30.0, float(wait)) if wait.replace(".", "", 1).isdigit() else 2.0 * (attempt + 1))
                continue
            if r.status_code != 200:
                return r.status_code, None, None
            try:
                return 200, r.json() or {}, None
            except ValueError:
                return 200, None, "ogiltig JSON"
        return 429, None, None


# ── Hjälp ─────────────────────────────────────────────────────────────────────

def _norm_title(title) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", str(title or "").lower()).split())


def title_similarity(a, b) -> float:
    a, b = _norm_title(a), _norm_title(b)
    if not a or not b:
        return 0.0
    if a in b or b in a:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


def _entries(markdown: str) -> tuple[dict[int, int], dict[int, tuple[int, str]], bool]:
    """(citerade n → rad, källförteckningens poster n → (rad, text), finns källförteckning)."""
    _, sections = rl.parse_sections(markdown)
    body, refs, _ = rl._split_regions(sections)
    return rl._citations(body), rl._reference_entries(refs), bool(refs)


def _load_cache(run_dir: Path) -> dict:
    path = Path(run_dir) / URL_CACHE
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (json.JSONDecodeError, OSError):
        return {}


def _save_cache(run_dir: Path, cache: dict) -> None:
    (Path(run_dir) / URL_CACHE).write_text(json.dumps(cache, ensure_ascii=False, indent=1) + "\n",
                                           encoding="utf-8")


# ── Kontrollerna ──────────────────────────────────────────────────────────────

def check_structure(markdown: str, sources: list[dict], claims: list | None, out: RefcheckResult) -> list[int]:
    """K1–K4. Returnerar de citerade n som finns i underlaget."""
    cited, entries, has_refs = _entries(markdown)
    by_n = {s["n"]: s for s in sources}
    if cited and not has_refs:
        out.findings.append(rl.Finding(MUST, "K1 källförteckning", "Källförteckning",
                                       "Källförteckningen saknas men texten citerar källor."))
    for n, line in sorted(cited.items()):
        if has_refs and n not in entries:
            out.findings.append(rl.Finding(MUST, "K1 ref-saknas", f"rad {line}, [{n}]",
                                           f"[{n}] citeras men saknas i källförteckningen."))
    uncited = sorted(n for n in entries if n not in cited)
    if uncited:
        out.findings.append(rl.Finding(MUST, "K2 ociterad", "Källförteckning",
                                       f"Posterna {rl._numlist(uncited)} citeras inte i texten."))
    claim_ns = set()
    for c in claims or []:
        if isinstance(c, dict) and isinstance(c.get("sources"), list):
            claim_ns |= {n for n in c["sources"] if isinstance(n, int)}
    unknown = sorted(n for n in set(cited) | set(entries) | claim_ns if n not in by_n)
    if unknown:
        out.findings.append(rl.Finding(MUST, "K3 okänd källa", "text, källförteckning och register",
                                       f"Källorna {rl._numlist(unknown)} finns inte i 01_sources.json. "
                                       "Ta bort dem eller ersätt med källor ur underlaget."))
    for n, (line, text) in sorted(entries.items()):
        src = by_n.get(n)
        if src is None:
            continue
        doi_m = _DOI_IN_ENTRY.search(text)
        if doi_m and src.get("doi") and doi_m.group(1).rstrip(".").lower() != src["doi"].lower():
            out.findings.append(rl.Finding(MUST, "K4 metadata", f"rad {line}, [{n}]",
                                           f"DOI i källförteckningen ({doi_m.group(1)}) är inte källans "
                                           f"DOI i underlaget ({src['doi']})."))
    out.checked["citerade"] = len(cited)
    out.checked["poster"] = len(entries)
    return sorted(n for n in cited if n in by_n)


def check_claims_readable(claims: list | None, sources: list[dict], out: RefcheckResult) -> None:
    """K8: ett påstående med status belagt måste vila på minst en källa som gått att läsa."""
    by_n = {s["n"]: s for s in sources}
    for c in claims or []:
        if not isinstance(c, dict) or c.get("status") != "belagt":
            continue
        nums = [n for n in c.get("sources") or [] if n in by_n]
        if nums and all(by_n[n].get("read_level") in UNREADABLE for n in nums):
            out.findings.append(rl.Finding(
                MUST, "K8 oläst belägg", f"register {c.get('id') or '?'}",
                f"Påståendet är märkt belagt men källorna {rl._numlist(nums)} har läsnivå "
                f"{', '.join(sorted({by_n[n]['read_level'] for n in nums}))}. Sänk statusen eller "
                "belägg med en läst källa."))


def check_doi(src: dict, http, out: RefcheckResult) -> None:
    """K5–K6 för en källa med DOI."""
    n, doi = src["n"], src["doi"]
    status, item, error = http.crossref(doi)
    if error or status is None:
        out.notes.append(f"[{n}] DOI {doi}: CrossRef kunde inte nås ({error}); inte kontrollerad.")
        return
    if status == 404:
        out.findings.append(rl.Finding(SHOULD, "K5 doi", f"[{n}]",
                                       f"DOI {doi} finns varken i CrossRef eller DataCite. Kontrollera att källan är rätt "
                                       "identifierad; bygg inte bärande påståenden enbart på den."))
        return
    if status != 200 or not item:
        out.notes.append(f"[{n}] DOI {doi}: CrossRef svarade {status}; inte kontrollerad.")
        return
    cr_title = (item.get("title") or [""])[0] if isinstance(item.get("title"), list) else item.get("title")
    sim = title_similarity(cr_title, src.get("title"))
    if sim < TITLE_SIMILARITY_MIN:
        out.findings.append(rl.Finding(SHOULD, "K6 doi-titel", f"[{n}]",
                                       f"CrossRef-titeln för DOI {doi} (\"{str(cr_title)[:90]}\") liknar inte "
                                       f"titeln i underlaget (\"{str(src.get('title'))[:90]}\"), likhet {sim:.2f}. "
                                       "Kontrollera källan innan den används som belägg."))


def check_url(src: dict, http, cache: dict, out: RefcheckResult) -> None:
    """K7 för en källa med URL (och utan DOI, som kontrolleras via CrossRef)."""
    n, url = src["n"], src["url"]
    if url in cache:
        status, error = cache[url]
    else:
        status, error = http.status(url)
        cache[url] = (status, error)
    if status is not None and 200 <= status < 400:
        return
    if status in NOTED_STATUSES:
        out.notes.append(f"[{n}] {url} svarade {status} (utgivaren nekar automatiska anrop); noterat.")
    elif status is None:
        out.findings.append(rl.Finding(SHOULD, "K7 url", f"[{n}]",
                                       f"{url} gick inte att nå ({error}). Kontrollera länken."))
    else:
        out.findings.append(rl.Finding(SHOULD, "K7 url", f"[{n}]",
                                       f"{url} svarade {status}. Kontrollera länken eller ange en arkivlänk."))


# ── Huvudfunktion ─────────────────────────────────────────────────────────────

def check(run_dir: Path, markdown: str, sources: list[dict], claims: list | None, version: int,
          http=None, network: bool = True) -> RefcheckResult:
    """Kör K1–K8 och skriv 03_refcheck_v<version>.md och .json. Kastar inte vid nätfel."""
    run_dir = Path(run_dir)
    out = RefcheckResult(version)
    cited = check_structure(markdown, sources, claims, out)
    check_claims_readable(claims, sources, out)
    by_n = {s["n"]: s for s in sources}
    if network:
        http = http or Http()
        cache = {k: tuple(v) for k, v in _load_cache(run_dir).items()}
        with_doi = [by_n[n] for n in cited if by_n[n].get("doi")]
        with_url = [by_n[n] for n in cited if not by_n[n].get("doi") and by_n[n].get("url")]
        with ThreadPoolExecutor(max_workers=DOI_WORKERS) as pool:
            list(pool.map(lambda s: check_doi(s, http, out), with_doi))
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            list(pool.map(lambda s: check_url(s, http, cache, out), with_url))
        _save_cache(run_dir, {k: list(v) for k, v in cache.items()})
        out.checked["doi"] = len(with_doi)
        out.checked["url"] = len(with_url)
    else:
        out.notes.append("Nätkontrollerna (CrossRef, URL) kördes inte.")
    out.findings.sort(key=lambda f: (f.level != MUST, f.rule, f.place))
    out.notes.sort()
    (run_dir / f"03_refcheck_v{version}.md").write_text(out.to_markdown(), encoding="utf-8")
    (run_dir / f"03_refcheck_v{version}.json").write_text(
        json.dumps(out.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    log.info("[S3a] referenskontroll v%d: %s, MÅSTE %d, BÖR %d", version, out.status,
             len(out.must), len(out.should))
    return out
