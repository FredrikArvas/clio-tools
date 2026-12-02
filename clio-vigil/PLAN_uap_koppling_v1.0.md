# PLAN — Koppling clio-vigil ↔ uap.encounter (v1.0, 2026-11-23)

Status 2026-11-23: sprint 0, 1 (delvis), 2, 3 byggda och testade lokalt (pytest). Inget deployat.
Avvikelser mot utkastet:
- Modellen heter `uap.encounter.passage` (inte `.source` — `uap.source` och `uap.anomaly.source` finns redan).
- `uap.encounter.article_ids` och `clio.media.article.encounter_ids/encounter_count` fanns redan; `encounter_count` är inte lagrat, så filtret "Flera encounters" bygger på nytt lagrat `has_multiple_encounters`.
- Pass 1 är en ja/nej-screening per transkriptbit (Ollama); Sonnet plockar ut incidenterna ur fönstren.
- Klar-markering via `raw_metadata.uap_extract`, inte state (transkriberade poster är redan `indexed`).
- Gemensam kriteriemodul `clio-uap/uap_criteria.py` används än så länge bara av vigil; `uap_enrich.py` och `afu_classify_docs.py` flyttas hit senare.

## Beslut

1. **Länken går via `clio.media.article`.** Vigil beror på media (`vigil_item_id`), uap beror på media (`article_ids`). Inget direktfält mellan `clio.vigil.item` och `uap.encounter`, inget korsberoende.
2. **Poddar klassas efter transkribering.** `--classify-uap` tar bara poster med text: `transcribed`, `captioned`, samt textposter utan ljud med `description` ≥ `MIN_TEXT_CHARS`. Poddar i `queued` klassas inte längre på titel.
3. **Dubbletter: skapa nytt, slå ihop senare.** Idempotens på artikellänken, inte på `encounter_id`.
4. **En post kan ge flera encounters** (flera berättare i en podd). Flaggas med `encounter_count`.
5. **Första versionen: bara förstahandsberättelser** (`source_role = first_hand`). Andrahands- och analyspoddar skapar inga encounters. `second_hand` finns som värde men är avstängt som förval.
6. **Matchning mot befintliga encounters är ett tips**, aldrig automatisk sammanslagning.

## Datamodell (Odoo)

- `uap.encounter.source` (ny, efter mönster från `uap.anomaly.source`): `encounter_id`, `article_id`, `timestamp_start`, `timestamp_end`, `quote`, `speaker`, `source_role` (first_hand / second_hand / analysis), `created_by` (vigil / afu / manuell).
- `uap.encounter.article_ids` (M2M, finns troligen redan via clio-afu) behålls för enkla fall. Verifieras först.
- `clio.media.article.encounter_count` (computed från källraderna) + filter "två eller fler" i vigil-vyerna.
- Brygg-modul `clio_vigil_uap` (auto_install, beror på båda) med smart buttons vigil.item ↔ encounter. Inget lagrat fält.

## Flöde

```
transkript/text ─► pass 1 (Ollama, bitvis): hitta kandidater + tidsstämplar
                ─► pass 2 (Sonnet via claude_backend): klassa varje förstahandsincident
                ─► skapa uap.encounter (status=pending) + uap.encounter.source
                ─► synka tillbaka till Odoo
                ─► tips: liknande befintligt encounter (datum + plats)
```

Omklassning ersätter bara pending-encounters som vigil själv skapat för artikeln. Godkända eller sammanslagna rörs aldrig.

## Sprintar

| # | Innehåll | Klass |
|---|---|---|
| 0 | Verifiera `article_ids` på `uap.encounter` i `~/clio-odoo-addons`; läs `uap_enrich.py` + `afu_classify_docs.py` för fältuppsättningen | U (Utred) |
| 1 | Gemensam klassningsmodul i `clio-uap/` (prompt, normalisering, fält) som vigil, afu och `uap_enrich` använder | I (Integration) — blockeras av: sprint 0, `uap_enrich` och afu får inte regressera |
| 2 | `uap.encounter.source` + `encounter_count` + vyer i Odoo (clio_uap / clio_media) | K (Känt) — ~3 filer, ~150 rader |
| 3 | Vigil: ny klassningsgrind (bara text), tvåpass-extraktion för långa transkript, `queue_for_approval` ersätts av skapande med källrader | I (Integration) — blockeras av: sprint 1 + 2 |
| 4 | Synk av klassningen tillbaka till Odoo (stänger öppen punkt 3 i vigil-NCC) | I (Integration) — blockeras av: sprint 3, synkkapplöpningen i CLAUDE.md |
| 5 | Brygg-modul `clio_vigil_uap` med smart buttons | K (Känt) — ~4 filer, ~80 rader |
| 6 | Likhetstips mot befintliga encounters | U (Utred) — datum/plats-kvalitet i de 65 000 befintliga ej kontrollerad |
| 7 | Merge-wizard `uap.encounter.merge` (unionera källor, arkivera det slagna) | U (Utred) — kolla först vad uap har installerat för dedup |

## Öppna frågor

- Hur ska talare i podden identifieras (whisper ger ingen diarisering)? Sannolikt LLM-gissning från kontexten, markerad som osäker.
- `source_role = second_hand` på sikt: egen kö, eller bara länkning till befintligt encounter?
- Testdata: välj 3–5 poddavsnitt med känt antal förstahandsberättelser som facit.

## Regler som gäller

- Ändra i worktree på `19.0`, pytest, push, `git pull --ff-only` på servern (ingen ocommittad serverkod).
- Modellnamn som konstanter, prompts separerade från logik (`claude_backend.MODEL_SONNET`).
- Odoo-modeller: chatter, graph, pivot, kanban med från start.
