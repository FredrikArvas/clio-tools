# CLAUDE.md — clio-library

Python-skript för bokbiblioteks-pipeline i clio-tools.
Verksamhets- och projektkontext: `C:\Users\fredr\Dropbox\projekt\Clio-projekt\Clio-Library\CLIO.md`

---

## Repo

`C:\Users\fredr\git\clio-tools\clio-library\`
Remote: github.com/FredrikArvas/clio-tools (branch: 19.0)

Odoo-modulen ligger separat: `C:\Users\fredr\git\clio-odoo-addons-passage\clio_library\`

---

## Skript

| Skript | Syfte |
|--------|-------|
| `enrich_books.py` | Google Books API → berika Notion-databas med år/ISBN/förlag |
| `import_books.py` | Importera böcker till Odoo |
| `import_copies.py` | Importera exemplar (fysiska böcker) |
| `import_json.py` | Importera från JSON (arvas_books_v3.json m.fl.) |
| `import_lasningar.py` | Importera läsningshistorik |
| `migrate_notion_to_odoo.py` | Flytta befintlig Notion-databas → Odoo |
| `migrate_ratings.py` | Migrera betyg |
| `match_bokid.py` | Matcha böcker mellan datakällor på bokID |
| `prepare_import.py` | Förbered importfil (normalisering, deduplicering) |
| `build_library_excel.py` | Exportera bibliotek → Excel |
| `taste_recommender.py` | Rekommendationsmotor — tillhör clio-reco (separat projekt) |
| `setup_credentials.py` | Engångsskript: spara Notion-token i .env |
| `check_deps.py` | Kontrollera beroenden |

---

## Konfiguration

Hemligheter i `.env` (git-ignorerad):
```
NOTION_TOKEN=secret_...
GOOGLE_BOOKS_API_KEY=...
```

---

## Datakällor (Dropbox)

Rådata och exporter ligger i `Dropbox/projekt/Clio-projekt/Clio-Library/`:
- GoodReads-exporter: `*GoodReads*.xlsx` (clio_reco_goodreads*.csv hör till clio-reco)
- Bokregister: `arvas_books_v3.json`, `bokregister_fysiska.csv`
- Runeberg: `Runebergfiles.zip`

---

## Roger-guide (exempelpaket)

`Dropbox/projekt/AI-startguider/roger_bokhylla_paket/` — komplett onboarding-guide för hela pipeline:n (steg 1–6). Generiska bilagor (prompt, Excel-mall, HTML-chatbot) återanvändbara för nya användare.

---

## Runeberg-katalog

Skript finns under `runeberg/`-undermappen. Status: importerad, ej verifierad mot Odoo.
