# 🔬 clio-research — Körinstruktion för Claude Code

> Autonomt, multi-lingualt evidensverktyg.
> Söker i globala forskningskällor, analyserar med Opus, granskar i oberoende session.

---

## Arkitektur (v2)

```
inbox/<run_id>.md   (ifylld PROMPT_TEMPLATE v2)
        │
        ▼
main.py (orkestrerare, state i ~/clio-research-runs/<run_id>/state.json)
        │
  S1 Insamling    Python-connectors  +  claude -p (Sonnet 4.6, WebSearch/WebFetch)
        │         → 01_sources.md + 01_sources.json
  S2 Analys       claude -p (Opus, inga nätverksverktyg)
        │         → 02_draft_v1.md  [kan begära EN extra sökning med NEEDS_SEARCH:]
  S3a Refcheck    Python, deterministisk: DOI→CrossRef, URL 200/3xx, [n]↔källlista
        │         → 03_refcheck_v1.md
  S3b Granskning  claude -p (Opus, NY session, inga verktyg utom WebFetch)
        │         → 03_review_v1.md  PASS / REVISE / FAIL
        │
        ├─ REVISE → S2 revision → v2.md → S3a/S3b (max 2 varv)
        ├─ FAIL   → needs_human, statusmail, ingen leverans
        ▼ PASS
  S4 Leverans     final.md → md2docx --profile aiab → final.docx
                  Dropbox-kopia + mail (clio-agent-mail) + Qdrant
```

**Statuser:** `inbox → collecting → analysing → reviewing → revising → ready_for_human → delivered`
(samt `needs_human`, `paused_limit`, `paused_auth`)

---

## Modellkonstanter

```python
MODEL_COLLECTOR = "claude-sonnet-4-6"   # S1
MODEL_ANALYST   = "claude-opus-5-5"     # S2, S3b
MODEL_REVIEWER  = MODEL_ANALYST
```

Opus-alias `opus` → 5.5, verifierat på servern 2026-10-28.

---

## Starta en körning (v2, servern)

v2 är driftsatt i en egen katalog: **`~/research-v2/clio-tools`** (gren
`claude/research-v2-fulltext-0aee83`, utrullad med `git bundle` + `scp`; `.env` är en länk till
`~/19.0/clio-tools/.env`). `~/19.0/clio-tools` körs inte av v2 och ska inte röras.

```bash
cd ~/research-v2/clio-tools
nohup python3 clio-research/main.py --protocol clio-research-NNN --niva delbar \
    [--save-to "/mnt/wde2/Dropbox/projekt/Clio-projekt/Clio Resarch/NN_mapp"] \
    > ~/logs/clio-research-NNN.log 2>&1 &
```

Protokollet läggs i `~/research-v2/clio-tools/clio-research/inbox/` (`NNN.md` före `NNN.json`).
Leveransen hamnar i `<save_to>/v2_<datum>/` (D4). `save_to` tas från `--save-to`, annars
protokollets `output.save_to`, annars OUTPUTPATHS-raden omräknad till `/mnt/wde2/Dropbox`
om mappen finns.

Miljövariabler: `CLIO_DOCX_PROFILE` (standard `aiab`), `CLIO_RESEARCH_MAIL=0` (inga mail),
`CLIO_RESEARCH_EMBED=0` (ingen Ollama, lexikalt urval), `CLIO_RESEARCH_ANALYST_TEXT_CHARS`,
`CLIO_RESEARCH_REVIEW_TEXT_CHARS`, `CLIO_RESEARCH_REVIEW_MODEL`, `CLIO_RESEARCH_RUNS_DIR`,
`CLIO_MAIL_DIR`.

---

## Körkatalog (utanför repot)

```
~/clio-research-runs/<run_id>/
  state.json            tillstånd (atomisk skrivning)
  protocol.md           kopia av inboxfilen
  01_sources.md/.json   insamling
  02_draft_vN.md        utkast (alla versioner sparas)
  02_passages.json      fulltexturvalet för analytikern (cache)
  02_shown_vN.json      läsomfånget per källa som analytikern såg i utkast N (intervall)
  03_review_texts_vN.json  läsomfånget granskaren såg i granskningen av utkast N
  03_lint_vN.md/.json   rapportkontroll (report_lint)
  03_refcheck_vN.md/.json  deterministisk referenskontroll (S3a)
  03_review_vN.md/.json granskning (S3b), svaren i 03_review_response_*.txt
  03_requirements_vN.json  kravlistan som skickade utkast N tillbaka till S2
  03_counter.md/.json   motbevisvarvet (B15, delbar)
  04_delivery.json      leveransen (Word, kopia, Qdrant)
  kallor/kNN.md         hela källtexterna
  final.md / final.docx
  run.log               steg, status, token-förbrukning per steg
```

Standardkatalog kan bytas med `CLIO_RESEARCH_RUNS_DIR`.

> **Viktigt:** körkatalogerna ligger **utanför** repot med avsikt — annars laddas
> repots CLAUDE.md in i `claude -p`-sessionerna.

---

## Säkerhetsmodell

- `ANTHROPIC_API_KEY` tas bort ur barnprocessens miljö → alltid prenumeration, aldrig API-debitering.
  Fällan: `.env` laddar nyckeln via `load_dotenv(override=True)` — `claude_runner.py` rensar den.
- Ingen roll har **både** filåtkomst och nätverk:
  - Insamlaren: `WebSearch, WebFetch` — inga filverktyg
  - Analytikern: inga verktyg
  - Granskaren: `WebFetch` — inga filverktyg
  - Python skriver alla filer. Injicerat kommando i en webbsida kan inte läsa `.env`.
- `--setting-sources project`: serverns globala `~/.claude/CLAUDE.md` (skämt, token-räkning) laddas inte.
- `--strict-mcp-config`: inga MCP-servrar från användarens konfiguration.

---

## Protokollfil (v2)

- Format: `.md` (ifylld PROMPT_TEMPLATE v2.0). Gammalt JSON-format stöds tills vidare.
- Gitignorerade på laptopen — skickas med `scp`:

```bash
scp inbox/clio-research-NNN.md clioadmin@100.107.127.104:~/research-v2/clio-tools/clio-research/inbox/
```

- Numrering följer Dropbox-mappnumret (mapp `021_UFO_klassificeringar` → `clio-research-021.md`).

Styrfält i `output`-blocket:
- `word: true` → genererar `.docx` via `md2docx --profile aiab`
- `save_to: /mnt/wde2/Dropbox/...` → Dropbox på servern (Windows-sökvägar fungerar inte)
- `phase_summaries: true` → sparar mellanliggande `.md`-filer per fas

---

## Statuskommandon

```bash
python3 clio-research/main.py --list
python3 clio-research/main.py --status clio-research-021_20261029_142300
python3 clio-research/main.py --resume clio-research-021_20261029_142300
```

---

## Fulltextmoduler (FT0–FT1, klar 2026-11-14)

### `contact.py`
Hanterar kontaktadressen som Unpaywall och Crossref kräver i API-anrop. Läser ur
`CLIO_CONTACT_EMAIL` i miljön; returnerar `None` om variabeln saknas. `redact(text)`
ersätter adressen (och URL-kodade varianter) med `<kontaktadress>` i felmeddelanden och
loggar. Adressen får aldrig hamna i sparade filer, loggfiler eller testdata.

### `source_model.py`
Definierar källformatet för `01_sources.json` och `make_source_id` (deterministiskt id som connectorerna sätter på råträffar) (kontraktet i PLAN_research_pipeline_v2.md
avsnitt 12). Konverterar rå API-träffar till källobjekt (`from_raw_hit`), validerar hela
listan mot kontraktet (`validate_sources`), och läser/skriver filen atomiskt. Fältnamnen
är bindande och får inte ändras; `FETCH_ROUTES` och `READ_LEVELS` speglar planens
terminologi exakt.

### `fulltext_fetcher.py`
Fulltextkedjan. Version 1.1.0, sprint FT0 + FT1 (PLAN_fulltext_v1.0.md avsnitt 5).

Nio steg i prioritetsordning, varav sex körs på `delbar`-nivå:
1. `openalex` – best_oa_location.pdf_url eller landningssida
2. `unpaywall` – url_for_pdf (kräver CLIO_CONTACT_EMAIL)
3. `core` – fullText eller downloadUrl
4. `semantic_scholar` – openAccessPdf.url via DOI-uppslag
5. `direct` – källans URL eller doi.org-länk
6. `wayback` – Internet Archive för URL:er som gav HTTP 403

`snabb` kör bara steg 1; `standard` kör 1–4 (utan semantic_scholar och wayback).
403-svar från innehållsanrop spåras i `_Context.got_403_urls` för Wayback-steget.
PDF extraheras med PyMuPDF, HTML med trafilatura. Nätverksfel kastas aldrig; de
skrivs i `fetch.error`. Inga omförsök och ingen förfalskad webbläsaridentitet.

### `connectors/metadata.py`
Gemensam tolkning av metadata för konnektorerna. `openalex_source_type` sätter
källtypen baserat på OpenAlex `type` och publaiceringsplatsens typ (journal/conference/
repository). `openalex_affiliations` och `crossref_affiliations` extraherar
landskoder och institutionsnamn ur `authorships`/`author`. `country_from_affiliation`
parsar ett affilieringssträngs sista kommaavgränsade led mot en lista på ~60 landsnamn.
Kodar inga gissningar: saknas uppgiften i API-svaret returneras `None` eller tom lista.

---

## Rapportsteget S2 (spår 2, 2026-11-15)

### `report_writer.py`
Analyssteget. Bygger prompten ur protokollet och `01_sources.json`, anropar
`claude_runner.run_claude` (roll `analyst`, `MODEL_ANALYST_QUICK` på nivå snabb, annars
`MODEL_ANALYST`) och delar svaret vid `<<<RAPPORT>>>`, `<<<REGISTER>>>` och `<<<SLUT>>>`.
Modellen skriver titel och avsnitten Kort svar till Luckor; Python skriver Metod,
Källförteckning (bara citerade källor, med läsnivå), Bilagor och sidfot. Filer:
`02_response_v<k>.txt`, `02_draft_v<k>.md`, `02_claims_v<k>.json`, `03_lint_v<k>.md`.
`revise()` tar en kravlista. Word via `clio-docx/md2docx.js --profile aiab` på nivå
standard och delbar (sökväg kan bytas med `CLIO_MD2DOCX`). Prompter: `config/prompts_v2.yaml`.

### `report_lint.py`
Deterministisk kontroll, regler R01–R20 (rubriker, tomma och avklippta avsnitt, avbrutet
svar, `[n]` mot källförteckning och underlag, obligatoriska avsnitt per nivå, tomma värden,
dubbla citat, negativa slutsatser, emojier, ställningstagande utan hypotes, läsnivå och
påståenderegistret). Ett MÅSTE ger `REVISE`. Avsnittsordningen per nivå
(`REQUIRED_SECTIONS`) är den enda källan för både prompt och kontroll.

---

## Flödet v2 (spår 5, 2026-11-15)

`main.py` är en tunn CLI. Flödet ligger i `pipeline.py` (ett steg per funktion i `STEP_HANDLERS`, ny logik för P3/P4 läggs till där), start och återupptag i `run_control.py`, tillståndet i `run_state.py`. Det äldre åttafasflödet ligger i `legacy/legacy_main.py`.

```bash
python3 clio-research/main.py --protocol clio-research-NNN [--niva snabb|standard|delbar]
python3 clio-research/main.py --resume <run_id> [--force]   # efter paused_limit, avbrott (--force efter needs_human)
python3 clio-research/main.py --list | --status <run_id>
python3 clio-research/main.py --resume <run_id> --force --manual-draft FIL [--manual-claims FIL]
```

`--manual-draft` (efter `needs_human`): utkastet kopieras in som nästa version (`02_draft_vN.md`,
registret som `02_claims_vN.json`; utan `--manual-claims` kopieras föregående versions register),
och en rad i Metod säger att versionen är manuellt reviderad. Flödet kör steget `S2_manual`
(rapportkontroll; MÅSTE → `needs_human`), S3a och ett extra granskningsvarv utanför varvtaket.
PASS → S4 som vanligt, med `manual_draft` i `04_delivery.json`, run.log och statusmailet.
REVISE (eller MÅSTE i S3a) → `needs_human` utan automatisk revision (`03_requirements_vN.json`);
`--resume --force` därefter ger ett revisionsvarv, se nedan.

`--resume --force` efter `needs_human` (state.forced, 2027-01-02) fortsätter i det steg där
körningen stannade och medger **ett** revisionsvarv efter S3 utöver varvtaket, även för ett
manuellt reviderat utkast:
- Stopp i `S3b_review`: **ett** nytt granskningsvarv av samma utkast (låsta krav, se S3b; inget
  är ändrat, så bara granskningens egna MÅSTE kan stå kvar). PASS → S4. REVISE → en revision →
  rapportkontroll → S3a → en kontrollgranskning. PASS → S4, annars `needs_human`.
- Stopp i `S3a_refcheck`: referenskontrollen körs om; MÅSTE ger samma enda revisionsvarv.
- Har körningen varv kvar (t.ex. stopp på ett misslyckat anrop) gäller de som vanligt; det
  forcerade varvet räknas in i dem.
- Stopp i `S2_manual` (rapportkontrollen av ett manuellt utkast): bara kontrollen körs om, ingen
  revision. Rätta och importera igen med `--manual-draft`.
- Stopp i `S2_analyse` (rapportkontrollens varv slut): ett revisionsförsök till enligt den sparade
  kravlistan, som förut. Vill man bara kontrollera om mot nya regler: `--manual-draft` med det
  senaste utkastet.
- Rapportkontrollens revisionsvarv inom det forcerade varvet fungerar som vanligt (högst 2).
- Nytt `--force` ger ett nytt varv; `--manual-draft` nollställer flaggan.
- Revision av ett manuellt utkast utgår från utkastet (inget `02_response_v<k>.txt` finns), och
  Metod anger att versionen är en automatisk revision av det manuella.

Slutkod: 0 `ready_for_human`, 2 protokollfel (även ogiltigt `--manual-draft`), 3 `paused_limit`/`paused_auth`, 4 `needs_human`.

- `protocol_parser.py` läser mallen (`inbox/<id>.md`, PROMPT_TEMPLATE v2.0) eller JSON. Nya fält:
  `Nivå` (standard om inget anges) och `Spridning` (intern). Huvudfråga, Del 3 och minst en sökterm krävs;
  kvarlämnade `{{…}}` ger fel. Det normaliserade protokollet sparas som `protocol.json` i körkatalogen.
- `collector.py` (S1): connectorer → källformat → grovsållning och kandidattak (40/80/120) → fulltextkedjan
  → kontrollpunkt `01_candidates.json` → insamlarmodellen (relevans per källa; webbfynd på standard och
  delbar, prompter i `config/prompts_s1.yaml`) → CrossRef-metadata för webbfynd med DOI (Python, aldrig
  modellens uppgifter) → nivåns tak (15/40/60) bland de relevanta, direkt före analogi före bakgrund
  → `01_sources.json`, `01_filtered.json`, `01_sources.md`, `kallor/`.
- S2: `report_writer.analyse`/`revise` + `check` (report_lint). MÅSTE → revision, högst `Max revisionsvarv`
  (2), sedan `needs_human`. Kravlistan per utkast sparas i `03_lint_v<k>.json`.
- S3a–S4 se nedan (2026-12-24).
- Tokens och modell per anrop i `run.log`; kontaktadressen maskas.

## Fulltext till analytikern, S3 och S4 (spår A, 2026-12-24)

### Fulltext: `passage_selector.py`
Tidigare såg analytikern bara `fetch.excerpt` (≤ 8 000 tecken, huvud + slut) inom 240 000
tecken totalt, och insamlaren 600 tecken. Nu:
- **Hela texten när den ryms.** Opus 5.5 har 1M tokens kontext; provat på servern 2026-12-24
  med 674k tecken (325k tokens) via `claude -p`. Budgeten är 1M tecken källtext för S2 på
  standard/delbar (≈ 400k tokens; lämnar plats för revisionens föregående utkast och svaret),
  300k på snabb (Sonnet), 400k för revisioner och granskaren (se Förbrukning).
- **Annars utdrag per delfråga.** Texten delas i ~1 500 tecken långa bitar; början och
  slutsatsavsnittet tas alltid med; sedan turas huvudfrågan och delfrågorna om att välja sin
  bästa bit. Poäng: bge-m3 via Ollama (cosinus) – det är samma inbäddning som relevansfiltret
  och Qdrant använder – med deterministisk lexikal reserv (idf-viktad termöverlapp) om
  Ollama inte svarar. Långa texter förgallras lexikalt till 60 bitar före inbäddningen (serverns GTX 1050 Ti tar ~1 s per bit).
- **Budget efter roll och längd** (direkt 3, analogi 1,5, bakgrund 1; vattenfyllning, så att
  korta texter inte tar mer än de behöver).
- **Märkning:** varje källblock säger `HELA TEXTEN` eller `UTDRAG … N av M tecken`, med
  `[… N tecken utelämnade …]` och vilken delfråga ett utdrag valdes för. Systemprompten
  förbjuder slutsatser om vad en källa med utdrag saknar.
- Urvalet cachas i `02_passages.json`, så att revisioner ser samma utdrag och bara nya
  källor (motbevisvarvet) räknas om.
- Insamlaren ser sammanfattning + mest frågenära avsnitt i fulltexten (1 800 tecken per
  källa, tak 220k tecken totalt), lexikalt urval för att hålla S1 snabbt.
- Säkerhetsmodellen är oförändrad: Python läser `kallor/` och lägger texten i prompten;
  ingen modell får filverktyg.

### S3a `ref_checker.py`
Deterministisk. K1–K4 (MÅSTE): `[n]` ↔ källförteckning ↔ `01_sources.json` ↔ register, DOI i
källförteckningen = källans DOI. K5–K6 (BÖR): DOI finns i CrossRef, CrossRef-titeln liknar
underlagets. K7 (BÖR): URL svarar 200/3xx; 401/403/429 noteras. K8 (MÅSTE): `belagt` på
källor som bara har titel. Nätfel blir aldrig MÅSTE. MÅSTE → revision (räknas som
granskningsvarv). URL-svar cachas i `03_urlcache.json`. DOI som saknas i CrossRef slås upp i
DataCite (Zenodo, OSF, figshare); DOI-uppslagen görs två åt gången med paus/omförsök vid 429.

### S3b `reviewer.py` och `counter_round.py`
- **Låsta krav** (`review_lock.py`, 2027-01-02; loopen konvergerade inte: 004, 009, 011, 014, 015
  fick nya MÅSTE varje varv). Från den andra granskningen får ett MÅSTE bara vara (a) ett MÅSTE
  ur förra granskningen som inte åtgärdats (`"previous": "K<n>"`, och kraven ska dela P-id, [n]
  eller ord) eller (b) text som är ny eller ändrad sedan det utkast den granskningen såg
  (`"quote"`, ordagrant, minst 12 tecken, eller ur en ändrad registerrad). Allt annat blir BÖR
  med märkningen `[nedgraderat från MÅSTE …]`; REVISE utan kvarvarande MÅSTE blir PASS. FAIL
  påverkas inte och räknas inte som förra granskning. Granskaren får sina MÅSTE, ändrad och
  borttagen text och ändrade registerrader. `03_review_v<k>.json` har `locked_to` och `degraded`,
  run.log likaså. Omgranskning av samma utkast sparar den tidigare som `03_review_v<k>_fore<n>`.
  Följd: ett allvarligt fel som upptäcks sent i oförändrad text stoppar inte leveransen, så läs
  BÖR-listan. Ren borttagning av text kan bara bli MÅSTE via ett tidigare krav.
- **MÅSTE** = sakfel, felcitat, påstående utan stöd i källan, negativ slutsats utan sökomfång.
  Formuleringar, omfång, referensdetaljer och läsnivåer är BÖR. Urvalsfel är MÅSTE bara när
  källan visar att en slutsats är fel (`include_sources` verkställs bara vid REVISE).
- Granskaren: Opus 5.5 (byts med `CLIO_RESEARCH_REVIEW_MODEL`, t.ex. `claude-sonnet-4-6`), roll `reviewer` (bara WebFetch), ny session. Ser protokollet (med
  dess granskningskriterier), utkastet, registret, rapportkontrollens BÖR, referenskontrollen,
  bortfiltrerade källor och källtexterna för de citerade källorna (hela texten eller utdrag
  valda per påstående och citat). Prompter: `config/prompts_s3.yaml`.
- B11 steg 2: granskaren kan begära hela texten för högst fem bortfiltrerade källor; ett
  andra anrop görs då. Urvalsfel (`include_sources`) flyttas från `01_filtered.json` till
  `01_sources.json` före revisionen.
- Verdikt PASS/REVISE/FAIL med MÅSTE/BÖR; PASS med MÅSTE räknas som REVISE. FAIL →
  `needs_human`. Revisioner efter S3: standard 1, delbar 2; därefter `needs_human`.
  Rapportkontrollens revisionsvarv räknas om per granskningsvarv.
- Motbevisvarvet (B15, bara delbar, en gång före första granskningen): insamlaren söker
  motexempel på flera språk utanför indexen; fynden går via CrossRef och fulltextkedjan in
  i `01_sources.json` (`phase_found: motbevis`) och visas för granskaren. Sökningarna loggas i
  `03_counter.md` (sökomfång för negativa slutsatser).

### Lärdomar från provkörningen 2026-12-24 (021, snabb, servern)
- **Utdatataket:** Claude Code delar svar vid 32 000 utdatatokens (tänkande räknas in) och
  `--output-format json` ger då bara sista delen. `claude_runner` sätter därför
  `CLAUDE_CODE_MAX_OUTPUT_TOKENS` per modell (Opus 5.5 128 000, Sonnet 4.6 64 000), och
  `report_lint` R06 räknar med samma tak.
- **Citat över sidbrytningar:** PDF-text har fotnoter och lösa tecken mitt i meningar.
  `report_lint.quote_found` godtar högst två avbrott om högst 700 tecken när orden i övrigt
  står i följd (citat under sex ord måste stå ordagrant).
- Ett snabbprov tog ≈ 50 min (S1 ≈ 9 min, S2 med Sonnet ≈ 10 min per utkast).

### Förbrukning och kandidattak (efter 021 delbar, 2026-12-24 kväll)
021 delbar tog två 5-timmarsfönster: S1 ≈ 1,0M tokens in (Sonnet, mest cacheläsning), sju
Opus-anrop à 0,47–0,49M (S2 ×4, S3b ×3) ≈ 3,3M, motbevisvarvet 0,64M (Sonnet). Anropen delar
ingen promptcache (minuter mellan dem), så det som räknas är mängden text.
- **Revisioner** ser fulltext bara för fokuskällorna: citerade i föregående rapport/register,
  nämnda i kraven, tillkomna efter första utkastet (motbevis, granskarens intag). Övriga visas
  med metadata och sammanfattning och märkningen att texten inte visas. Budget 400k tecken
  (`CLIO_RESEARCH_REVISION_TEXT_CHARS`), cache `02_passages_rev.json`. Första utkastet har kvar 1M.
- **Granskaren** 400k tecken (tidigare 900k) för citerade källor, utdrag valda per påstående.
- Uppmätt efter ändringen (021 v4, 2026-12-24 20:48): granskningen 312k tokens in (förut 468–490k);
  granskarens andra pass (läser bortfiltrerade källor, B11) kostade 400k till. Uppskattning per
  delbar-körning med två granskningsvarv: Opus ≈ 3,3M → ≈ 2,0–2,4M tokens in (revisionerna ej
  uppmätta än). Nästa steg om det behövs: andra passet bara med de begärda texterna.
- `run.log` visar `cache_läst=` när anropet läste ur promptcachen.
- **Kandidattaket** (40/80/120) fylls med kvot per delfråga: grovsållningen mäter likhet mot
  huvudfrågan och varje delfråga, och frågorna turas om att välja sin mest lika källa. Förut
  rankades bara mot huvudfrågan, och Cockrell m.fl. (2023) föll bort med likhet 0,345.
  Det räckte inte: Cockrells sammanfattning nämner inte samstämmighetsmätningen (bästa plats
  170 av 437 mot någon fråga). Därför reserveras högst 20 % av taket för källor från
  tidskrifter och domäner som protokollets webbmål pekar ut (`priority_venues`), högst
  likhet först – Cockrell ligger i Journal of Scientific Exploration.
- Gränsträffar som "You've hit your 5-hour limit · resets 8:30pm" ger `paused_limit`.
- Konto- och inloggningsfel ("this login reached its time limit and cannot be renewed",
  "Credit balance is too low", även när de bara står i stderr) ger `paused_auth` (slutkod 3,
  kontrollpunkt som vid gränsen). Statusmailet säger att någon måste logga in på nytt eller
  fylla på krediten; `--resume` fortsätter sedan där körningen stannade.

### Läsomfånget mellan analytiker och granskare (2026-12-25)
009 v6 och 004 v5 gick till `needs_human` på MÅSTE som bara gällde läsomfånget: revisionen
fick andra och kortare utdrag än granskaren, analytikern skrev "saknas i utdragen" och
granskaren citerade samma avsnitt. Nu (`read_scope.py`):
- Analytikerns och granskarens urval sparas som teckenintervall (`02_shown_vN.json`,
  `03_review_texts_vN.json`; positioner i texten utan litteraturlista).
- Revisionen får **unionen** av sitt eget urval och granskarens fönster för varje källa
  som kraven nämner med [n] och varje källa som föregående rapport påstod saknade text.
  Avsnitten märks "vald för: granskarens utdrag". Det kan ta revisionen över 400k-budgeten
  med högst granskarens egen mängd.
- Granskaren ser vid varje källa "Analytikern såg: hela texten / N av M tecken (tecken …)"
  och ombeds ange teckenposition för krav om avsnitt analytikern inte såg; uppgifter om
  läsomfång i rapporten blir BÖR.
- Före revisionen flaggar Python deterministiskt meningar i föregående rapport som säger att
  text saknas i utdragen eller anger "N av M tecken" för en källa granskaren sett. De blir
  MÅSTE-krav först i kravlistan, med granskarens och revisionens läsomfång.
- Analytikerns systemprompt förbjuder teckenantal och "saknas i utdragen" i rapporten.

### S1-connectorer (2026-12-25)
- `connectors/arxiv.py`: arXiv API (Atom), alla ord måste finnas, högst ett anrop per 3 s,
  DOI 10.48550/arxiv.<id> om arXiv inte anger förlagets. "arXiv" i Del 2 blir nu en
  indexsökning, inte ett webbmål. Akronymen UAP ger träffar om "universal adversarial
  perturbations"; grovsållningen och insamlaren sorterar bort dem.
- `connectors/core_api.py`: tomma `sourceFulltextUrls`/`journals` fällde hela sökningen
  ("list index out of range"); nu tolereras de, och en trasig post hoppas över.

### S4 `delivery.py` och `notify.py`
- Qdrant får även källornas fulltext (`type: fulltext`, bitar om ~1 500 tecken utan
  litteraturlista, med `text` i payload). Fyll på i efterhand: `python3 clio-research/qdrant_indexer.py`.
- Källförteckning och bilagor levereras i `<protokoll>_bilagor.md/.docx`; huvudrapporten slutar
  med en hänvisning dit. `final_full.md` i körkatalogen är hela rapporten (Qdrant indexerar den).
  Granskaren får utkastet utan `## Bilagor`.
- `final.md`, `final.docx` via `node clio-docx/md2docx.js … --profile $CLIO_DOCX_PROFILE`
  (standard `aiab`; spår B:s `research` när den finns), kopia till `save_to/v2_<datum>/`
  (rapport, granskning, referenskontroll, motbevisvarv, källunderlag, register), Qdrant
  `vigil_research` (fel loggas, leveransen fortsätter). Word-fel stoppar inte leveransen.
- Statusmail (B12) vid start, `ready_for_human` (Word bifogad), `needs_human`, `paused_limit`,
  bara till Fredrik. Skickas via clio-agent-mail i en **egen process**, så att dess `.env`
  aldrig laddas i pipelinens process. `CLIO_RESEARCH_MAIL=0` stänger av.

## Aktuellt utvecklingsläge: v2

| Sprint | Status | Innehåll |
|--------|--------|----------|
| P0 Grund | ✅ Klar 2026-10-28 | `claude_runner.py`, `run_state.py`, 20 tester gröna |
| P1 Insamling | ✅ Byggd 2026-11-15 (spår 5) | `protocol_parser.py`, `collector.py`, flödet i `main.py` – ej provkört med modell |
| P2 Analys | ✅ 2026-11-15, fulltext 2026-12-24 | S2-prompt, versionerade utkast, fulltexturval (`NEEDS_SEARCH` ej byggt) |
| P3 Granskning | ✅ Byggd 2026-12-24 | `ref_checker.py`, `reviewer.py`, `counter_round.py`, revisionsloop |
| P4 Leverans | ✅ Byggd 2026-12-24 | `delivery.py`, `notify.py`; driftsatt i `~/research-v2/clio-tools` |
| P5 Drift | Väntar P4 | systemd-timer, `paused_limit`-återupptag |

Plan: `C:\Users\fredr\Dropbox\projekt\Clio-projekt\Clio Resarch\PLAN_research_pipeline_v2.md`

---

## R1.x pipeline (legacy/)

Den gamla 8-fas-pipelinen är flyttad till `clio-research/legacy/` (`legacy_main.py`, `protocol_loader.py`,
`citation_chaser.py`, `report_builder.py`, `pdf_builder.py`, `word_builder.py`, `status_mailer.py`,
`reindex_vigil_research.py`, `archive/`). Den hanterade körningarna 001–022 och raderas när de är färdiga och
re-indexerade. Delade moduler ligger kvar i `clio-research/`: `search_runner`, `credibility_scorer`,
`relevance_filter`, `embedder`, `qdrant_indexer`, `connectors/`.

```bash
python3 clio-research/legacy/legacy_main.py --protocol clio-research-021   # --list | --status | --resume
```

`--legacy` finns inte längre i `main.py`. Stoppa R1.x-tjänsten på servern innan denna ändring driftsätts.

| Fas | Label |
|-----|-------|
| 1–4 | Scoping, Broad, Regional, Adversarial (Python-connectors) |
| 5 | Citation chase |
| 6/6.5 | Credibility scoring + relevansfilter (cosine ≥ 0.15, top 100) |
| 7 | Rapport (Sonnet via API) |
| 8 | Delivery (mail + Qdrant) |

### Kända begränsningar (R1.x)

- **Semantic Scholar:** API-nyckel ogiltig — returnerar 403
- **CyberLeninka:** JavaScript-SPA, scraping fungerar ej tills R1.5 / Playwright
- **Qdrant:** `vigil_research`-kollektionen måste återskapas på servern efter Ollama-migrationen (radera och återskapa med dim 1024 — matchar nu bge-m3). Körningar 001–022 behöver re-indexeras.
- **Relevanströskel:** `MIN_SIMILARITY = 0.20` (i `relevance_filter.py`). Om Ollama inte svarar fallbackar filtret tyst till `relevance_score=0.5` och tar upp till 60 källor utan filtrering.

---

## Backlog (v2)

- [ ] Ny Semantic Scholar API-nyckel ([semanticscholar.org/product/api](https://www.semanticscholar.org/product/api))
- [ ] Re-indexera körningar 001–022 mot ny Ollama-embedding (radera `vigil_research`, kör om `qdrant_indexer.index_report` per körning)
- [ ] Semantisk X/Y-scoring i kvadrantdiagrammet
- [ ] Höj relevanströskel → 0.25–0.30 efter Semantic Scholar-återkoppling (bge-m3 kan ge högre absoluta scores)

---

*Plan v2: `Dropbox/projekt/Clio-projekt/Clio Resarch/PLAN_research_pipeline_v2.md`*
*Kontext: `Dropbox/projekt/Clio-projekt/Clio Resarch/CLIO.md`*
