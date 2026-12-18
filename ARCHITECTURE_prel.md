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
- Samlar RSS, YouTube, webbsidor (domän `ufo`, ~29 källor inkl. ufo.se, csblogg.ufo.se)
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

## Öppna frågor (2026-12-13)

1. **vigil.item vs media.article** — är `clio.vigil.item` nödvändig som separat modell,
   eller kan vigil-state flyttas in i `media.article`?
2. **AFU-arkiv** — hur integreras stora historiska arkiv (afu.se, framtida källor)
   utan att tynga vigil-pipelinen?
3. **UAP ↔ media-länk** — ska `uap.encounter` alltid ha en `media.article`-koppling,
   eller är det ett parallellt spår?
4. **vigil.db roll** — varför finns SQLite bredvid Odoo? Är det ett prestandaval
   eller ett historiskt arv?

---

## Nästa steg för kartläggning

- [ ] Förstå vigil.db ↔ Odoo-relationen (varför båda?)
- [ ] Kartlägg ufo.se + csblogg.ufo.se-insamlingen
- [ ] Bestäm AFU:s roll i arkitekturen
- [ ] Dokumentera clio-rag-flödet
