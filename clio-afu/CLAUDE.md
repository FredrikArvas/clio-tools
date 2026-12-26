# CLAUDE.md — clio-afu

Teknisk referens för AFU-analys (Archives for the Unexplained).
Verksamhets- och projektkontext: `C:\Users\fredr\Dropbox\projekt\UAP\UAP Research project\Archives for the Unexplained - AFU\CLIO.md`

---

## Server

```
clioadmin@100.107.127.104 (Tailscale)
~/19.0/clio-tools/clio-afu/
```

---

## Scripts — aktuella

| Script | Roll |
|--------|------|
| `afu_files_crawl.py` | Kartlägger files.afu.se (manifest + nedladdning) |
| `afu_scrape.py` | WordPress-blogg scraper (afu.se) |
| `afu_rescrape_playwright.py` | Playwright-baserad skraper |
| `afu_enrich.py` | Ollama-klassificering (transmorf-taxonomi) |
| `afu_classify_docs.py` | Transmorf-klassificering av AFU-dokument |
| `afu_backfill_article_fields.py` | Backfill klassningsfälten på clio.media.article |
| `afu_create_encounters.py` | Encounter-skapande från checkpoint |
| `afu_analyze.py` | Statistisk suppressionsanalys |
| `afu_import_media.py` | WordPress → clio.media.article (resume-safe) |
| `import_afu_documents_media.py` | AFU-dokument → clio.media.article |
| `import_larry_hatch.py` | Aktuell Larry Hatch-import (baserad på fas1_v6.py) |
| `fas1_v6.py` | U.RND-parser, aktuell version |
| `extract_afu_documents_text.py` | Extraherar text ur nedladdade AFU-dokument → `clio.media.article.body` |
| `run_imports.sh` | Kör alla Databases-importer |

**Föråldrat (rör inte):**
- `afu_import.py` — 5 dokumenterade buggar, PDF-vägen ersatt av `import_afu_documents_media.py`; ligger kvar i repot
- `archive/` — tidigare `fas1_*`-versioner (engångsskript)

---

## Datafiler

| Fil | Innehåll |
|-----|----------|
| `data/afu_files_manifest.jsonl` | Fil-index, 42 000+ poster |
| `data/afu_archive_index.pdf` | Master-katalog 131 MB |
| `data/downloads/` | Nedladdade filer (Databases, Documents, Topics, UFO-reports) |
| `docs/URND_format.md` | Binärformat-spec för U.RND |
| `PLAN_Larry-Hatch-portering.md` | Självbärande plan, kör i egen session |

---

## Larry Hatch — U.RND-format

Fixbreddsposter: 122-byte filhuvud + 18 122 poster × 112 byte.
`(2 029 786 − 122) / 112 = 18 122.000` exakt.
Summary: offset 31 i posten, 78 tecken.

**Kritisk fallgrop:** koden `3111` är *datumprecision* (år/månad/dag/tid, 0–3), **inte** typkod. `afu_import.py` härlede felaktigt `encounter_class` ur denna.

Modulkrav: `depends = ["base"]` — får INTE bero på `clio_uap` (delbarhetskrav).

---

## Kommandoreferens

```bash
# Status crawl
tail -f /tmp/afu_files.log
wc -l ~/19.0/clio-tools/clio-afu/data/afu_files_manifest.jsonl

# Starta om crawl
cd ~/19.0/clio-tools/clio-afu
nohup python3 afu_files_crawl.py --mode both > /tmp/afu_files.log 2>&1 &

# WordPress-scraping (kör i separata sessioner, dagar emellan)
nohup python3 afu_scrape.py --group news  > /tmp/afu_news.log 2>&1 &
nohup python3 afu_scrape.py --group posts > /tmp/afu_posts.log 2>&1 &

# WordPress → clio.media.article (resume-safe)
python3 afu_import_media.py

# Enrichment + klassificering
nohup python3 afu_enrich.py --model qwen2.5:3b > /tmp/afu_enrich.log 2>&1 &
python3 afu_classify_docs.py

# Encounters
python3 afu_create_encounters.py

# Analys
python3 afu_analyze.py
```

---

## Spårbarhetsprincip

Varje datapunkt ska ha direkt länk tillbaka till källan på afu.se eller files.afu.se. Inga slutledningar utan källhänvisning.

| Skede | Spårbarhetsfält |
|-------|----------------|
| Manifest | `url` = direktlänk till filen |
| Blogg-poster | `url` = WordPress-permalink |
| Enrichment | `url` kopieras till varje klassificerad post |
| Odoo-import | `source_notes` med URL till ursprungsfil |

---

## Transmorf-taxonomi (tekniska axlar)

- **Craft:** Skywatcher klass I–X
- **Entities:** Nordic · TallGray · ShortGray · LongGray · Reptilian · Mantid · Hybrid · Energy
- **ETH-skala:** 0 (förklarat) → 5 (officiellt bekräftat)
- **Intelligence indicator:** 0 → 3 (direktkontakt)

Fullständig taxonomi: NCC #transmorf
