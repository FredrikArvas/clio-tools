# clio-vigil — CLAUDE.md

Medieövervakningspipeline: RSS, YouTube, webb → filter → transkription → RAG → digest.

## Körningsläge

**Server:** `clioadmin@100.107.127.104`
**Aktiv sökväg:** `~/19.0/clio-tools/clio-vigil/` (branch `19.0`, enda aktiva branchen)
**Schemaläggning:** `clio-vigil.timer` → `run_vigil.sh` i loop: pass 1 `--summarize --index --classify-uap --max 50`, pass 2 `--run --download --max 10`, pass 3 `--transcribe --summarize --index --classify-uap --max 10`. Digest: `clio-vigil-digest.timer` 06:30 (skickar mail). Watchdog: `clio-vigil-watchdog.timer`

```bash
cd ~/19.0/clio-tools/clio-vigil
python main.py --run --domain ufo          # Samla in + filtrera
python main.py --transcribe --max 5        # Transkribera (GPU, Whisper)
python main.py --summarize --max 10        # Summera (Claude)
python main.py --index --max 10            # Indexera (Qdrant)
python main.py --digest                    # Skicka digest-mail
python main.py --full --all-domains        # Hela pipeline
python main.py --stats                     # Statistik
```

## Dataarkitektur (tre lager)

```
SQLite vigil.db           ← kanonisk pipeline-state (kör på server)
    ↓ sync_items_from_conn()
clio.vigil.item (Odoo)    ← pipeline-objekt, state machine, prioritet, transkript
    ↑ vigil_item_id
clio.media.article (Odoo) ← redaktionellt arkiv (lobbying, journalister, research)
```

**Viktig regel:** `clio.vigil.item` är sanningskällan i Odoo. `clio.media.article` innehåller
INTE egna vigil-fält — all vigil-data nås via `vigil_item_id`-länken.

## Källkonfiguration

**Källor lagras i Odoo** (`clio.vigil.source`) — inte i YAML.
`run_pipeline()` läser från Odoo via `read_sources(odoo_env, domain_id)`.
YAML (`config/ufo.yaml`) används bara för domänmetadata: keywords, thresholds, whisper_model.

Aktiva UFO-källor (2026-07-19): 29 st (13 rss, 7 youtube, 5 google_news, 3 web, 1 facebook)

## Odoo-modeller

| Modell | Syfte |
|---|---|
| `clio.vigil.source` | Bevakningskällor med source_type, channel_id, google_news_query m.m. |
| `clio.vigil.item` | Pipeline-objekt: state, relevance_score, priority_score, transcript_snippet |
| `clio.media.article` | Redaktionellt arkiv med `vigil_item_id → clio.vigil.item` |

## Nyckelnycklar — odoo_writer.py

- `read_sources(env, domain)` — hämtar aktiva källor från Odoo
- `build_sources_config(sources)` — konverterar till collectors-format
- `sync_items_from_conn(env, conn)` — upsert SQLite → clio.vigil.item
- `sync_items_to_media(env, conn)` — upsert basdata + vigil_item_id → clio.media.article
- `write_heartbeat(env, status, count, message)` — agenthälsa
- `write_sources(env, sources)` — upsert källor till clio.vigil.source

## Tillståndskedja

```
discovered → filtered_in / filtered_out
           → queued
           → downloaded        (audio nedladdad)
           → transcribing / transcribed / captioned
           → uap_classified
           → indexed
           → notified
           → failed            (markeras och hoppas över — blockerar inte kön)
```

## Collectors

| Modul | Trigger |
|---|---|
| `collectors/rss_collector.py` | RSS + Google News, läser `domain_config["sources"]["rss"]` |
| `collectors/youtube_collector.py` | yt-dlp, läser `domain_config["sources"]["youtube_channels"]` (kräver `channel_id`) |
| `collectors/google_news_collector.py` | Google News RSS, läser `domain_config["sources"]["google_news"]` |

## Gotchas

- YouTube-källors `channel_id` måste vara satt i Odoo (t.ex. `@theblackvault`) — annars ger yt-dlp HTTP 400
- Spotify-källors URL fungerar inte med youtube_collector — markera dem inaktiva i Odoo
- `run_pipeline()` tar `odoo_env` som parameter — det är INTE en global variabel
- `sync_items_to_media()` skriver bara basdata + länk — duplicera INTE vigil-fält i clio.media.article
- `build_sources_config()` hör hemma i `odoo_writer.py`, inte `main.py`
- Transkriptfiler lagras i `data/transcripts/vigil_{id}.json` på servern
- **`VIGIL_ODOO_URL` måste vara värdnamnet** (`https://uap.arvas.international`), aldrig IP:port. Odoo kör `dbfilter = ^%d$` → via IP filtreras `uap` bort och svaret blir "Authentication failed" (orsakade synkstopp 2026-09-25 → 2026-10-18)
- `get_odoo_env()` kräver alla fyra `VIGIL_ODOO_URL/DB/USER/PASSWORD` (clio-bot) — ingen fallback till `ODOO_*` (aiab/personligt konto). clio-bot måste vara med i gruppen Clio Admin i uap (heartbeat)
- Odoo-synk körs **en gång i slutet** av varje `main.py`-körning (`_odoo_sync()` begär, `_odoo_sync_now()` utför)
- **Språk (`language`):** `clio.vigil.item.language` är en ISO 639-1-kod (`Char`, constraint `[a-z]{2,3}`) sedan clio_vigil 19.0.1.10.0 — tidigare Selection en/sv/pt/other. `_item_to_vals()` synkar språket; `multi` (källegenskap = okänt per avsnitt) → tomt. Källans språk (`clio.vigil.source.language`, Selection en/sv/pt/multi) är utgångsvärde och styr Whisper-modell: `sv` → kb-whisper. Svenska källor MÅSTE ha `sv`, annars transkriberas de med turbo
- `--classify-uap` använder samma uap-anslutning — koppla aldrig upp med `clio_odoo.connect()` utan argument (ger aiab)
- **Ingen ocommittad kod på servern.** Handpatchar på servern och fixar på sidogrenar har regresserat (lang/country två gånger). Ändra i en worktree på `19.0`, pytest, push, `git pull --ff-only` på servern
- **Transkriberingskön (2026-11-08, d1485c1 + 191a409):** bara `downloaded` (och strandade `transcribing` med `whisper_segment > 0`) transkriberas. Text-RSS utan `enclosure_url` ligger kvar i `queued` och går till `--classify-uap`. 0 segment utan SIGTERM → `failed`. Preemption sker bara för `downloaded`, och pausat objekt med `audio_path` går tillbaka till `downloaded`
- **UAP-koppling vigil ↔ uap.encounter (2026-11-23, `PLAN_uap_koppling_v1.0.md`):** länken går via `clio.media.article` — vigil.item och uap.encounter känner inte till varandra (`clio_vigil → clio_media ← clio_uap`). `--classify-uap` tar bara poster MED text: transkriberade (`transcribed`, `captioned` och senare) samt textposter utan ljud (`queued`, ingen `enclosure_url`, description ≥ `MIN_TEXT_CHARS`). Poddar klassas aldrig på titel. Två pass: Ollama screenar transkriptbitar (`classifiers/uap_extractor.py`), Sonnet klassar fönstren och plockar ut **flera incidenter per post** (`uap_classifier.py`); kriterierna delas via `clio-uap/uap_criteria.py` (laddas med importlib — clio-uap har egna `config.py`/`main.py`). Version 1 skapar bara **förstahandsberättelser** (`ACCEPTED_SOURCE_ROLES`). Varje incident blir ett pending `uap.encounter` + `uap.encounter.passage` (position, citat, talare) + `article_ids`-länk (`uap_encounter_writer.py`). Idempotent via deterministiskt `encounter_id` (`VIGIL_<sha1(url|minut)>`); omkörning ger inga dubbletter. Dubbletter mot befintliga encounters slås ihop manuellt i efterhand (merge-wizard återstår). Klar-markering: `raw_metadata.uap_extract` (inte state — transkriberade poster är redan `indexed`); bara textposter flyttas `queued → uap_classified`. Kräver `clio_uap` ≥ 19.0.1.9.0 i uap (modellen `uap.encounter.passage`) — uppgradera modulen INNAN vigil körs med den nya koden. Äldre `AUTO_*`-encounters (titelklassade) har ingen artikellänk och kan bli dubbletter av de nya
- **Inkrementell Odoo-synk (2026-11-08):** SQLite-triggern `vigil_items_changed` sätter `changed_at` vid varje UPDATE som inte bara stämplar synk-kolumnerna. `sync_items_from_conn`/`sync_items_to_media` skickar bara rader där `changed_at > odoo_item_synced_at`/`odoo_media_synced_at` (eller stämpel saknas) och stämplar med tiden *före* läsningen. Misslyckade rader och artiklar utan `vigil_item_id`-länk får stämpeln NULL och försöks igen. Full synk sker automatiskt var 24:e timme (`vigil_meta.last_full_sync:*`) eller med `--full-sync`. Databas utan triggern (t.ex. `tests/test_media_sync.py`) → full synk utan stämplar. Rör inte `state_updated_at` för synkens skull — den styr `pull_state_changes`
- **Digest (2026-11-08):** inget skickades 28 aug–8 nov. Tre orsaker, alla åtgärdade: (1) digesten gav upp direkt med exit 0 när pipelinen höll `/tmp/clio-vigil.lock` — nu väntar `--digest`/`--full` upp till `DIGEST_LOCK_WAIT_SECONDS` (2700 s) och avslutar med exit 75 om låset aldrig släpps; (2) `TimeoutStartSec=300` i `clio-vigil-digest.service` dödade körningen under den gamla helsynken — höjd till 3600 (måste vara > låsväntan + körtid); (3) digesten krävde `summary`, men summarizern läste bara transkript, så RSS/Google News fick aldrig någon. Nu sammanfattas textposter med `description` ≥ `MIN_TEXT_CHARS` (400), `summarize_item` flyttar bara transcribed/captioned till summarized (indexed ligger kvar), och digesten visar description när summary saknas (`_item_blurb`)
- **Claude via prenumerationen (2026-11-08/09):** lokal AI är principen — Ollama (`LOCAL_MODEL`) tar alla sammanfattningar under `CLAUDE_THRESHOLD` (0.5). Poster ≥ 0.5 och all UAP-klassificering går till Sonnet 4.6 via `claude -p` (clioadmin är inloggad). Gemensam kod i `claude_backend.py`, som använder `clio-research/claude_runner.py` — den tar bort `ANTHROPIC_API_KEY` ur miljön så att API:t inte debiteras. Kvotgräns ger `SubscriptionLimitError` och inga fler anrop i processen. Summarizern faller då tillbaka på Ollama; klassificeraren avbryter och låter posterna ligga kvar som `queued` (kvalitet före tid, Fredriks beslut). Fel i `claude -p` lämnar också posten queued. `VIGIL_CLAUDE_BACKEND=api` sätter bara summarizern på API:t. Fällor: serverns `~/.claude/CLAUDE.md` (tokenfot, skämt) laddas trots `--setting-sources project` — systemprompten får `OUTPUT_ONLY_INSTRUCTION` och `strip_cli_extras` klipper vid `📊`/`🎪`/`---`. `--bare` kräver API-nyckel. claude_runner laddas via importlib och måste registreras i `sys.modules` före `exec_module` (dataclass)
- **Synkkapplöpning:** `pull_state_changes` låter Odoo vinna om `write_date` är nyare än `state_updated_at`. En full synk läser alla rader i början (~15 min) och kan skriva gammalt state om SQLite ändras under tiden; den inkrementella tar sekunder men risken finns kvar i fönstret. Ändra aldrig state för hand mitt i en körning — vänta tills timrarna står still. `--summarize` ensam tar ett *eget* lås (`/tmp/clio-vigil-summarize.lock`) och kan alltså köra samtidigt som huvudkörningen
- **Helsynk tar ~15 min** (15 000+ objekt, vigil.item + media.article) — sker nu en gång per dygn i stället för två gånger per körning
- `Wrong value for clio.vigil.item.language: 'fi'` (3 YouTube-poster) → uap kör äldre clio_vigil med Selection-språk; uppgradera modulen i uap så att Char-fältet gäller
- `write_sources`/`read_sources`: `clio.vigil.source` har **inte** fälten `lang`/`country` — skicka dem aldrig (a2d77a5)
- Manuell stegvis körning: `~/vigil_manual.sh` på servern (utan digest), logg i `~/logs/vigil-manual-*.log`. Stoppa `clio-vigil.timer` + `clio-vigil-watchdog.timer` först (kräver sudo, Fredrik)

## Odoo-larm (2026-10-18)

`main.py` skriver `odoo: ok|unavailable`, `odoo_error` och `odoo_ok_at` i `data/.vigil_status` (status `error` om Odoo saknas).
`vigil_watchdog.py` mailar när Odoo varit otillgänglig > 30 min, därefter max en påminnelse/24 h, och mailar "återställd" när det går igen.
Larmstatus: `odoo_health` i `~/logs/vigil_watchdog_state.json`.

**`clio-vigil-summarize.timer` är pausad sedan 2026-10-18** — samtidiga helsynkar från två processer skrev tillbaka gammalt state till SQLite (`pull_state_changes`, "Odoo vann"). Huvudpipelinen summerar ändå i pass 1. Starta inte timern igen förrän synken är enkelriktad och inkrementell (punkt 4–5 i `genomlysning-2026-10-18.md`).

## Odoo-addon

Repo: `~/clio-odoo-addons/clio_vigil/` (branch `19.0`)
Databas: `uap` (https://uap.arvas.international)
Uppgradera: `docker exec odoo19-odoo-1 odoo -c /etc/odoo/odoo.conf -u clio_vigil -d uap --stop-after-init`
Starta om efter uppgradering: `docker restart odoo19-odoo-1`

---

## Embedding-backend — GPU-problematik (dokumenterat 2026-07-20)

### Rotorsak: go runner saknar GPU-stöd

Ollama 0.20.7 använder två runners beroende på modellarkitektur:
- **llama runner** — för LLM-modeller (GPT, Llama etc.) → GPU-offload fungerar
- **go runner** — för BERT-arkitektur-modeller (inkl. bge-m3) → **GPU stöds ej**

`bge-m3` är en BERT-modell → go runner väljs alltid → 100% CPU → ~226 sek/objekt.

Bekräftat i loggar:
```
source=runner.go:965 msg="starting go runner"   ← BERT-path, ej llama-path
GPULayers:[]                                     ← noll GPU-lager tilldelade
device=CPU size="1.0 GiB"                        ← all vikt på CPU
```

CUDA-backends finns (`/usr/local/lib/ollama/cuda_v12/libggml-cuda.so`) men laddas aldrig för go runner.
Parametern `num_gpu` i API-anropet saknar effekt för embedding-modeller.

GPU-hårdvara: GTX 1050 Ti (4 GB), CUDA 12.5, drivrutin 555.42.06 — fungerar tekniskt men når aldrig go runner.

### Lösningsalternativ (ej genomförda)

**Alt 1 — Byt embedding-modell till llama-arkitektur**
`nomic-embed-text` (GPT-NeoX) → llama runner → GPU offload fungerar.
Nackdel: 768 dimensioner (mot bge-m3:s 1024) → kräver ny Qdrant-kollektion + full re-indexering.

**Alt 2 — text-embeddings-inference (TEI) container** ← rekommenderas om GPU krävs
HuggingFace TEI ger fullständigt GPU-stöd för BERT-modeller inkl. bge-m3:
```bash
docker run --gpus all -p 8080:80 \
  ghcr.io/huggingface/text-embeddings-inference:turing-1.5 \
  --model-id BAAI/bge-m3
```
Kompatibel API (OpenAI-format). GTX 1050 Ti = "turing"-bild (compute cap 6.1).
Nackdel: extra container, 1050 Ti är lågprioritet i TEI:s GPU-stöd.

**Alt 3 — Acceptera CPU** (nuvarande läge)
~226 sek/objekt, ca 40 objekt i kön = ~2,5 h för full re-indexering.
Fungerar men kan inte hinna med löpande inmatning vid högt flöde.

### Nuvarande körstatus (2026-07-20)

Nohup-körning av 40 `transcribed`-objekt startades föregående session.
Kolla status:
```bash
ps aux | grep indexer
# eller
python main.py --stats
```

### Beslut (2026-07-20): CPU räcker — ingen GPU-åtgärd krävs

Flödesanalys:
- Löpande drift: ~20 nya objekt/dag → ~75 min indexering → pipelinen klar långt innan nästa körning
- Engångsjobb (re-indexering): 50–100 objekt → 3–6 h nohup, stör inget

**CPU är tillräcklig. TEI-container och modellbyte är onödig komplexitet för detta flöde.**
Återöppna frågan först om objekt/dag ökar till hundratals.

Snabbstart vid framtida felsökning:
```
# Kolla Qdrant-läge
curl -s http://localhost:6333/collections/vigil_ufo | python3 -c "import sys,json; print(json.load(sys.stdin)['result']['points_count'])"

# Kolla pipeline-state
sqlite3 data/vigil.db "SELECT state, count(*) FROM vigil_items GROUP BY state ORDER BY count(*) DESC;"

# Re-indexera (kör i bakgrunden, från clio-vigil-mappen)
nohup ../.venv/bin/python indexer.py --run --domain ufo --max 100 >> ~/logs/reindex_DATUM.log 2>&1 &
```

---

## Re-indexering — RSS/Google News-objekt med ofullständig text (TODO)

826 objekt i `uap_classified` (källa: rss + google_news) saknar fulltext och indexerades
med bara rubrik + beskrivning som fallback (genomfört 2026-07-20).

När RSS-scraping förbättras (fulltext från artikelsidor), re-indexera så här:

Steg 1 — hitta objekt indexerade utan transkript:
  sqlite3 data/vigil.db "SELECT id, title, source_type FROM vigil_items WHERE state='indexed' AND source_type IN ('rss','google_news') AND transcript_path IS NULL;"

Steg 2 — radera gamla Qdrant-punkter (annars dubbletter):
  Använd payload-filter på item_id (punkterna har uuid som ID, inte item_id):
  client.delete(collection_name="vigil_ufo", points_selector=FilterSelector(filter=Filter(must=[FieldCondition(key="item_id", match=MatchValue(value=ITEM_ID))])))

Steg 3 — återställ state för att trigga om-indexering:
  sqlite3 data/vigil.db "UPDATE vigil_items SET state='uap_classified' WHERE id IN (...);"

Steg 4 — kör indexer med lämpligt --max.

OBS: delete måste ske via payload-filter, inte punkt-ID.

---

---

## Watchdog (installerad 2026-07-20)

Script: `~/19.0/clio-tools/clio-vigil/vigil_watchdog.py`
Timer: `clio-vigil-watchdog.timer` — kör var 10:e minut via systemd
State: `~/logs/vigil_watchdog_state.json` (räknare per tjänst, nollställs dagligen)

Bevakar: `clio-vigil.service`, `clio-vigil-uap.service`, `clio-vigil-download.service`
Vid `failed`: startar om max 3 ggr/dag, mailar `fredrik@arvas.se` vid varje händelse.
Efter 3 misslyckanden: mailar "ger upp — manuell åtgärd krävs", stoppar omstarter för dagen.

Logg: `~/logs/vigil_watchdog.log`

---

## Odoo-vyer (uppdaterat 2026-07-20)

Alla tre menyval i Clio Vigil använder nu `clio.media.article` som modell:

| Meny | Filter |
|---|---|
| **Kö** | `data_source IN [vigil_ufo, vigil_ai]` + `vigil_item_id.state IN [queued, downloaded, transcribing, transcribed]` |
| **Klara objekt** | `data_source IN [vigil_ufo, vigil_ai]` + `vigil_item_id.state IN [indexed, notified, uap_classified, captioned]` |
| **Alla objekt** | `data_source IN [vigil_ufo, vigil_ai]`, grupperat på `vigil_state` som förval |

`clio.vigil.item`-vyerna (list/form/kanban/graph) är kvar för Pipeline-adminsidan.

`vigil_state` är ett `related`-fält på `clio.media.article` (via `vigil_item_id.state`) definierat i `clio_vigil/models/clio_media_article_ext.py`. Möjliggör group_by i Odoo.

Vyer: `list, kanban, graph, pivot, form` på alla tre.

---

## Cockpit — dubbel statuskälla

Cockpiten (`clio.vigil.pipeline`) visar två separata statusar:

| Fält | Källa | Uppdateras av |
|---|---|---|
| `heartbeat_last_run` | `clio.tool.heartbeat` | `write_heartbeat()` i slutet av timer-körning |
| `last_completed` | `.vigil_status`-fil på disk | trigger_runner.py (knapp-klick) + nu även main.py (timer) |

Fr.o.m. 2026-07-20 skriver `main.py` `.vigil_status` i slutet av varje körning med `triggered_by=systemd.timer`.
Status-filen: `~/19.0/clio-tools/clio-vigil/data/.vigil_status` (monterad som `/mnt/clio-tools/clio-vigil/data/.vigil_status` i Docker).
