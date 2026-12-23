#!/usr/bin/env python3
"""
afu_www_import.py — Importerar lokalt crawlade www.afu.se-sidor → clio.media.article

Körs på servern (clioadmin@100.107.127.104) efter att HTML-filerna kopierats dit.
Använder Odoo XML-RPC API — inga DB-lösenord behövs.

Stödjer:
  - Mappar med index.html (rekursivt)
  - Rena HTML-filer utan undermapp (t.ex. I07423~N)
  - Resume-safe: hoppar over article_id som redan finns

Förutsättningar:
  .env i samma mapp med VIGIL_ODOO_PASSWORD (se .env.example)

Kör på servern:
    cd ~/clio-tools/clio-afu
    python3 afu_www_import.py [--dry-run] [--max N] [--crawl-dir PATH]
"""

import argparse
import hashlib
import os
import re
import sys
import xmlrpc.client
from datetime import datetime, timezone
from pathlib import Path

from bs4 import BeautifulSoup
from dotenv import load_dotenv

load_dotenv()

# ── Konfiguration ──────────────────────────────────────────────────────────────

ODOO_URL  = os.getenv("VIGIL_ODOO_URL", "http://localhost:8079")
ODOO_DB   = os.getenv("VIGIL_ODOO_DB", "uap")
ODOO_USER = os.getenv("VIGIL_ODOO_USER", "admin")
ODOO_PASS = (
    os.getenv("VIGIL_ODOO_PASSWORD")
    or os.getenv("ODOO_ADMIN_PASSWORD")
    or os.getenv("ODOO_PASSWORD")
)

DEFAULT_CRAWL_DIR = Path("/mnt/wde2/clio-afu.se-data/www.afu.se")

SKIP_SLUGS = {
    "wp-content", "wp-includes", "wp-json",
    "feed", "sitemap", "comments",
}

SKIP_URL_PARTS = ["/category/", "/tag/", "/author/", "/page/"]

# ── Odoo-anslutning ────────────────────────────────────────────────────────────

def odoo_connect():
    if not ODOO_PASS:
        raise SystemExit(
            "FEL: inget Odoo-lösenord hittades. "
            "Sätt VIGIL_ODOO_PASSWORD i ~/clio-tools/clio-afu/.env"
        )
    common = xmlrpc.client.ServerProxy(f"{ODOO_URL}/xmlrpc/2/common")
    uid = common.authenticate(ODOO_DB, ODOO_USER, ODOO_PASS, {})
    if not uid:
        raise SystemExit(
            f"FEL: Odoo-autentisering misslyckades för {ODOO_USER}@{ODOO_URL}"
        )
    models = xmlrpc.client.ServerProxy(f"{ODOO_URL}/xmlrpc/2/object")
    return uid, models


def _kw(models, uid, model, method, args, kwargs=None):
    return models.execute_kw(ODOO_DB, uid, ODOO_PASS, model, method, args, kwargs or {})


# ── HTML-parsning ──────────────────────────────────────────────────────────────

def _meta(soup, prop=None, name=None) -> str:
    if prop:
        tag = soup.find("meta", property=prop)
    else:
        tag = soup.find("meta", attrs={"name": name})
    return (tag.get("content") or "").strip() if tag else ""


def _extract_body(soup) -> str:
    for tag in soup(["script", "style", "nav", "footer", "header", "aside"]):
        tag.decompose()
    for cls in [".entry-content", ".post-content", "article", "main"]:
        el = soup.select_one(cls)
        if el:
            return el.get_text(separator="\n", strip=True)
    return soup.get_text(separator="\n", strip=True)


def parse_html_file(html_path: Path) -> dict | None:
    try:
        content = html_path.read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        return {"_error": str(e), "_path": str(html_path)}

    soup = BeautifulSoup(content, "html.parser")

    canonical_tag = soup.find("link", rel="canonical")
    url = (canonical_tag.get("href") or "").strip() if canonical_tag else ""
    if not url:
        url = _meta(soup, prop="og:url")
    if not url or not url.startswith("https://www.afu.se/"):
        return None

    slug = url.rstrip("/").split("/")[-1]
    if slug in SKIP_SLUGS or url == "https://www.afu.se/":
        return None
    if any(x in url for x in SKIP_URL_PARTS):
        return None

    title = _meta(soup, prop="og:title")
    if not title:
        h1 = soup.find("h1")
        title = h1.get_text(strip=True) if h1 else ""
    if not title:
        t = soup.find("title")
        title = re.sub(r"\s*[-–|]\s*AFU\s*$", "", t.get_text(strip=True)) if t else ""
    title = title[:500]

    published = _meta(soup, prop="article:published_time")
    if not published:
        time_tag = soup.find("time", attrs={"datetime": True})
        published = time_tag.get("datetime", "") if time_tag else ""
    published = str(published)[:19].replace("T", " ") if published else False

    category = _meta(soup, prop="article:section")
    tags_raw = soup.find_all("meta", property="article:tag")
    tags = ", ".join(t.get("content", "").strip() for t in tags_raw if t.get("content"))

    description = _meta(soup, prop="og:description") or _meta(soup, name="description")

    body_text = _extract_body(soup)
    if description and description not in body_text:
        body_text = description + "\n\n" + body_text
    if category or tags:
        appendix = []
        if category:
            appendix.append(f"[Kategori: {category}]")
        if tags:
            appendix.append(f"[Taggar: {tags}]")
        body_text = body_text + "\n\n" + " ".join(appendix)

    author = _meta(soup, prop="article:author")
    if author and "facebook.com" in author:
        author = False

    article_id = hashlib.sha256(url.encode()).hexdigest()[:16]

    return {
        "article_id":   article_id,
        "url":          url,
        "title":        title,
        "source":       "afu.se",
        "data_source":  "afu_www",
        "media_type":   "article",
        "language":     "sv",
        "published":    published,
        "first_seen":   datetime.now(tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        "body":         body_text,
        "body_snippet": body_text[:500] if body_text else False,
        "author":       author or False,
        "fetch_status": "success",
        "_path":        str(html_path),
    }


# ── Insamling av HTML-filer ────────────────────────────────────────────────────

def collect_html_files(crawl_dir: Path) -> list[Path]:
    files = []
    # Rena HTML-filer direkt i roten (I07423~N etc.) — utan suffix, >10 kB
    for f in crawl_dir.iterdir():
        if f.is_file() and not f.suffix and f.stat().st_size > 10_000:
            files.append(f)
    # index.html rekursivt i undermappar
    for idx in crawl_dir.rglob("index.html"):
        parts = set(idx.parts)
        if parts & SKIP_SLUGS:
            continue
        files.append(idx)
    return files


# ── Import ─────────────────────────────────────────────────────────────────────

BATCH_SIZE = 100


def import_pages(uid, models, pages: list[dict], dry_run: bool) -> tuple[int, int, int]:
    inserted = skipped = errors = 0

    for batch_start in range(0, len(pages), BATCH_SIZE):
        batch = pages[batch_start:batch_start + BATCH_SIZE]
        valid = [p for p in batch if "_error" not in p]
        error_pages = [p for p in batch if "_error" in p]

        for p in error_pages:
            print(f"  FEL [parse] {p['_path']}: {p['_error']}")
            errors += 1

        if not valid:
            continue

        if dry_run:
            for i, p in enumerate(valid, batch_start + 1):
                print(f"  [DRY] {i:4d}  {p.get('title', '?')[:60]}")
                print(f"         {p['url']}")
            inserted += len(valid)
            continue

        ids_in_batch = [p["article_id"] for p in valid]
        urls_in_batch = [p["url"] for p in valid]
        existing_records = _kw(
            models, uid, "clio.media.article", "search_read",
            [["|", ["article_id", "in", ids_in_batch], ["url", "in", urls_in_batch]]],
            {"fields": ["article_id", "url"], "context": {"active_test": False}},
        )
        existing_ids = {r["article_id"] for r in existing_records if r["article_id"]}
        existing_urls = {r["url"] for r in existing_records if r["url"]}

        to_create = [
            {k: v for k, v in p.items() if not k.startswith("_")}
            for p in valid
            if p["article_id"] not in existing_ids and p["url"] not in existing_urls
        ]
        batch_skipped = len(valid) - len(to_create)
        skipped += batch_skipped

        if to_create:
            try:
                _kw(models, uid, "clio.media.article", "create", [to_create])
                inserted += len(to_create)
            except Exception as e:
                errors += len(to_create)
                print(f"  FEL [create batch {batch_start}–{batch_start + BATCH_SIZE}]: {e}")

        done = batch_start + len(batch)
        print(f"  [{done}/{len(pages)}] +{inserted} ny, skip {skipped}, fel {errors}")

    return inserted, skipped, errors


# ── Main ───────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Importera www.afu.se-crawl → clio.media.article")
    parser.add_argument("--dry-run",   action="store_true")
    parser.add_argument("--max",       type=int, default=0)
    parser.add_argument("--crawl-dir", type=Path, default=DEFAULT_CRAWL_DIR)
    args = parser.parse_args()

    if not args.crawl_dir.exists():
        sys.exit(f"FEL: crawl-mappen hittades inte: {args.crawl_dir}")

    print(f"Samlar HTML-filer från: {args.crawl_dir}")
    html_files = collect_html_files(args.crawl_dir)
    print(f"  Hittade: {len(html_files)} filer")

    print("Parsas...")
    pages, parse_errors = [], 0
    for f in html_files:
        result = parse_html_file(f)
        if result is None:
            continue
        if "_error" in result:
            parse_errors += 1
        pages.append(result)
    print(f"  Parsade: {len(pages)} sidor ({parse_errors} parsfel, "
          f"{len(html_files) - len(pages) - parse_errors} hoppade listsidor)")

    if args.max:
        pages = pages[:args.max]
        print(f"  Begränsat till: {args.max}")

    if not pages:
        print("Inga sidor att importera.")
        return

    uid = models = None
    if not args.dry_run:
        print(f"\nAnsluter till Odoo: {ODOO_URL} (db={ODOO_DB})")
        uid, models = odoo_connect()
        print("Ansluten!")

    print(f"\nImporterar {'(dry-run) ' if args.dry_run else ''}{len(pages)} sidor...")
    inserted, skipped, errors = import_pages(uid, models, pages, dry_run=args.dry_run)

    print(f"\nKlart!")
    print(f"  Nya rader:  {inserted}")
    print(f"  Hoppade:    {skipped} (article_id eller url finns redan)")
    print(f"  Fel:        {errors}")


if __name__ == "__main__":
    main()
