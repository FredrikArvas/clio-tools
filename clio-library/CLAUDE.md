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
| `goodreads_fetch.py` | Playwright: hämta familjens Goodreads-hyllor → CSV (se nedan) |
| `setup_credentials.py` | Engångsskript: spara Notion-token i .env |
| `check_deps.py` | Kontrollera beroenden |
| `tradedoubler_probe.py` | Prova om Bokus/Adlibris har produktflöden (kräver `TRADEDOUBLER_PRODUCTS_TOKEN` i `clio-tools/.env`) |

---

## Konfiguration

Hemligheter i `.env` (git-ignorerad):
```
NOTION_TOKEN=secret_...
GOOGLE_BOOKS_API_KEY=...
```

---

## Goodreads-hämtning (`goodreads_fetch.py`)

Goodreads saknar öppet API och CSV-export finns bara för det egna kontot. Scriptet läser
andra användares "Mina böcker"-lista (`/review/list/<id>`) i en inloggad Playwright-session.

Engångsinstallation:
```powershell
pip install playwright   # använder installerade Google Chrome (inget extra webbläsarpaket)
python clio-library\goodreads_fetch.py --login   # logga in manuellt, tryck Enter
```
Sessionen sparas i `~\.clio\goodreads-profile` (lösenord hanteras aldrig av scriptet,
profilen ligger utanför git).

Körning:
```powershell
python clio-library\goodreads_fetch.py --list                    # visa profiler
python clio-library\goodreads_fetch.py                           # alla, hylla "read"
python clio-library\goodreads_fetch.py --only <nyckel> <nyckel> --shelf all
python clio-library\goodreads_fetch.py --debug                   # spara HTML om en profil ger 0 böcker
```
- Profilerna ligger utanför git i `Dropbox/projekt/Clio-projekt/Clio-Reco/goodreads_profiles.json`
  (annan fil: `--profiles`). En post per person:
  `{"key": "...", "user_id": "...", "slug": "...", "relation": "..."}`.
- Utdata: `clio-library/output/goodreads/goodreads_<nyckel>_<hylla>.csv` + `goodreads_alla_<hylla>.csv`
  (`;`-separerad, UTF-8 med BOM för Excel). Flytta/kopiera till Dropbox-mappen vid behov (`--out`).
- Kolumner: profil, goodreads_user_id, book_id, titel, forfattare, isbn, isbn13, betyg (1–5),
  snittbetyg, sidor, utgivningsar, datum_last, datum_tillagd, status, hyllor, recension, url.
- `--shelf all` hämtar en hylla i taget (listraderna visar inte hylla): `status` = Goodreads exklusiva
  hylla (read, to-read, currently-reading, egna som did-not-finish), `hyllor` = status + egna taggar.
- Man ser bara det en profil delar med dig: vänskap på Goodreads krävs för privata profiler.
- Om en profil ger 0 böcker: kör `--debug`, kontrollera sparad HTML i `output/goodreads/debug/`.
  Selektorerna (`tr.bookalike`, `td.field.*`) följer Goodreads klassiska tabellvy och kan
  behöva justeras om Goodreads ändrar markup.
- Webbläsaren körs synlig (headed) som standard: i dold läge ger Goodreads tom sida. Stäng Chrome-fönstret från `--login` innan hämtning (profilen kan bara användas av en process).
- Respektera Goodreads villkor: endast egen/medgiven familjedata, låg takt, ingen massinsamling.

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
