# Clio-plattformen — Arkitekturöversikt (preliminär, 2026-12-13)

> Arbetsversion. Skapad under kartläggningssession. Korrigeras löpande.

---

## Systembeskrivning

Clio är en plattform för mediebevakning och UAP-forskning med en gemensam
datakärna i Odoo 19 (`uap`-databasen på EliteDesk GPU-servern).

---

## Centralt nav: `clio.media.article`

Ett objekt per original-mediakälla. Alla pipelines konvergerar hit.

```
Källa (URL, lokal fil, RSS-post, video, podd, PDF)
    → clio.media.article
        ← clio.vigil.item    (länk via vigil_item_id — vigil-specifik state)
        ← uap.report         (UAP-specifik berikning, skapas vid senare tillfälle)
```

**Viktigt:** `clio.media.article` äger inga vigil-fält direkt — de nås via `vigil_item_id`.

---

## Pipelines

### clio-vigil (löpande, automatisk)
- Samlar RSS, YouTube, Google News (domän `ufo`, ~29 källor: 13 rss, 7 youtube, 5 google_news, 3 web, 1 facebook).
  Insamlare finns bara för rss, youtube och google_news. **ufo.se och csblogg.ufo.se finns INTE
  som vigil-källor** (kontrollerat i Odoo `clio.vigil.source` 2026-12-23) — de samlas in på annat sätt.
- SQLite `vigil.db` = kanonisk pipeline-state på servern
- Synkar till `clio.vigil.item` + `clio.media.article` i Odoo
- Skickar digest-mail till prenumeranter

### clio-uap (manuell/batch)
- Importerar externa UAP-databaser (NUFORC ~80k, CUAP ~26k, GEIPAN ~3k, m.fl.)
- Tvåstegsmodell: `uap.report` (staging) → `uap.encounter` (kanonisk)
- Berikar med ETH-hypotes och klassificering via Claude

### clio-afu (engångsjobb, framtid oklar)
- `afu_www_import.py` — importerar crawlade www.afu.se-sidor
- Skriver direkt till `clio.media.article` (data_source = afu_www)
- Volym för stor för vigil-flödet — kräver separat hantering
- **Öppen fråga:** ska detta integreras i vigil eller fortsätta som engångsjobb?

### clio-rag (indexering)
- Vektoriserar och lagrar i Qdrant
- Kollektioner: `vigil_ufo`, `vigil_uap`, `clio_books`, `clio_ncc`, `clio_bible`, `vigil_research`
- Qdrant = både vektorisering och lagring (index + payload)

---

## Databaser

| Databas | Plats | Innehåll |
|---------|-------|----------|
| PostgreSQL `uap` | Odoo 19, port 8079, EliteDesk | Alla Odoo-modeller |
| SQLite `vigil.db` | Server `~/19.0/clio-tools/clio-vigil/` | Pipeline-state för vigil |
| Qdrant | EliteDesk localhost:6333 | Vektorindex per domän |

---

## Moduler med arkitektursdokumentation

| Modul | Fil |
|-------|-----|
| clio-vigil | `clio-vigil/CLAUDE.md` → `## Dataarkitektur` |
| clio-uap | `clio-uap/CLAUDE.md` → `## Arkitektur` |
| clio-music | `clio-music/ARCHITECTURE.md` |
| clio-vision | `clio-vision/CLAUDE.md` → `## Arkitektur` |
| clio-research | `clio-research/CLAUDE.md` → `## Arkitektur (v2)` |

**Saknar dokumentation:** `clio-rag`, `clio-afu`, `clio_uap` (odoo-addon), `clio-agent-mail`

---

## Webbcrawlar (rådata på disk, kontrollerat 2026-12-23)

Speglade webbplatser på servern under `/mnt/wde2/`. Inget cron-jobb, ingen timer och inget skript
i repot nämner `ufo.se` eller `csblogg` — insamlingen verkar vara manuella crawl-körningar.

| Mapp | Storlek | Filer | Äldsta / nyaste fildatum |
|------|---------|-------|--------------------------|
| `clio-ufo.se-data` | 2,5 GB | 2 487 | 2017-09-12 / 2026-12-07 |
| `clio-csblogg.ufo.se-data` | 15 GB | 165 793 | 2017-09-11 / 2026-12-18 |
| `clio-afu.se-data` | 373 MB | 3 228 | 2024-09-24 / 2026-12-07 |
| `clio-files.afu.se-data` | 204 GB | 875 765 | 2004-04-05 / 2026-12-21 |

- Arbetsmapp för crawlen: `Dropbox\projekt\UAP\UFO Sverige\` — `uap_site_crawl_prompt.md` (v2.0, 2026-12-07),
  site-YAML i `sites/` (`ufo_se.yaml`, `csblogg_ufo_se.yaml`, `afu_se.yaml`) och analysskript
  (sentiment, personregister). Crawlern `uap_site_crawl.py` är tänkt att skriva till `clio_media_article`
  men ligger inte i den mappen. Sajterna ufo.se och csblogg.ufo.se är nedlagda (2026-09-24), så de är
  engångsarkiv, inte löpande källor.
- Läge i Odoo (`clio.media.article`, 78 134 poster, kontrollerat 2026-12-23): `source = ufo.se` 0,
  `csblogg.ufo.se` 0, `afu.se` 305 (data_source tomt). Crawlen av ufo.se/csblogg är alltså **inte importerad**.
- Odoo-fördelning per data_source: vigil_ufo 31 862, afu_* (files.afu.se) ca 32 300, gdelt 12 964,
  google_news_rss 542, bashartv 71, tomt 339.
- **Avvikelse:** 305 afu.se-poster finns redan trots att `afu_www_import.py` bara dry-run-körts enligt
  föregående session. Orsak ej utredd — kontrollera innan omkörning (skriptet hoppar över kända `article_id`).
- `clio-uap-harvest.timer` (söndagar 03:04) kör `uap_harvest.py` — det är UAP-incidenter, inte dessa sajter.
- Filändringsdatum kan vara källsidans datum eller crawl-datum; det är inte verifierat vilket.
- Okänt: vilket verktyg som gjorde crawlen av ufo.se/csblogg, och om nya sidor hämtas om.

---

## Öppna frågor (2026-12-13)

1. **vigil.item vs media.article** — är `clio.vigil.item` nödvändig som separat modell,
   eller kan vigil-state flyttas in i `media.article`?
2. **AFU-arkiv** — hur integreras stora historiska arkiv (afu.se, framtida källor)
   utan att tynga vigil-pipelinen?
3. **UAP ↔ media-länk** — ska `uap.encounter` alltid ha en `media.article`-koppling,
   eller är det ett parallellt spår?
4. **vigil.db roll — kartlagd 2026-12-23.** SQLite är pipeline-motorn: insamling, filter,
   nedladdning, transkribering, summering, indexering och UAP-klassning körs mot `vigil_items`.
   Odoo är en spegel för UI (`clio.vigil.item` + `clio.media.article`, synk i slutet av varje körning,
   inkrementellt på `changed_at`, full synk var 24:e timme) och en styrkanal tillbaka: bara `state` och
   `priority_score` läses från Odoo, och Odoo vinner om dess `write_date` är nyare.
   Källkatalogen ligger i Odoo (`clio.vigil.source`). Historik: SQLite först (2026-04-18),
   Odoo +12 dagar, dubbelskrivning till media.article 2026-07-10.
   **Ägandet av `state` är delat** och gav race conditions 2026-10-18. CLAUDE.md pekar ut
   enkelriktad synk som mål men det finns inget designdokument. Kvar att läsa: `genomlysning-2026-10-18.md`.

---

## Nästa steg för kartläggning

- [x] Förstå vigil.db ↔ Odoo-relationen (varför båda?) — se öppen fråga 4
- [x] Kartlägg ufo.se + csblogg.ufo.se-insamlingen — se avsnittet "Webbcrawlar (rådata på disk)"
- [ ] Reda ut de 3 `web`-källorna och 1 `facebook`-källan i vigil — saknar insamlare i main.py
- [ ] Bestäm AFU:s roll i arkitekturen
- [ ] Dokumentera clio-rag-flödet
