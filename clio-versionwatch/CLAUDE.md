# clio-versionwatch — CLAUDE.md

Daglig bevakning av att tjänsterna på EliteDesk kör senaste release. Kodord (planerat): `vwatch`.

## Flöde

`registry.yaml` → **probe** läser körande version → **upstream** hämtar senaste release → **checker** jämför →
nya fynd → **assess** låter Claude bedöma brådska → **mailer** skickar → **state** minns vad som rapporterats.

Inget nytt och inget öppet = inget mail; inga nya fynd = inga Claude-tokens. Scriptet gör allt deterministiskt; Claude används bara
för att tolka release notes.

## Körning

```bash
cd ~/19.0/clio-tools/clio-versionwatch
python vwatch.py --dry-run                 # visa rapport, ändra ingenting
python vwatch.py --dry-run --assess        # med Claude-bedömning
python vwatch.py --only Qdrant --dry-run   # en tjänst
python vwatch.py                           # skarpt (det timern kör)
python vwatch.py --force --no-mail         # rapportera allt igen (ignorera state), inget mail
python -m pytest tests -v                  # 137 tester, ingen server/nätverk behövs
```

**Claude-inloggningen** testas varje körning (`claude_checks.py`, Haiku). Nekas den blir det ett 🔴-fynd `claude_auth`; finns `CLAUDE_CODE_OAUTH_TOKEN` i `.env` provas både den och `claude auth login`.

**Schemaläggning:** `clio-versionwatch.timer` dagligen 07:30 (efter apt-daily-upgrade, som går 06:00–07:00).
Unit-filer i `deploy/` — installeras med sudo (Fredrik):
`sudo cp deploy/clio-versionwatch.{service,timer} /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl enable --now clio-versionwatch.timer`
Logg: `~/logs/clio-versionwatch.log`. State: `~/logs/versionwatch_state.json`.

## Registret (`registry.yaml`)

Ny tjänst = nytt block. Probe-typer: `docker_exec`, `docker_label`, `http`, `cmd`. Upstream-typer: `github_release`,
`github_tags`, `endoflife`, `github_branch`. `{host}` i URL = `host:` överst. Cykler för endoflife kan skrivas
`{major}` / `{major_minor}` och fylls i från körande version. Regexet har en versionsgrupp; namngiven grupp
`build` tolkas som byggdatum (Odoo).

Verifierat 2026-12-22: alla probes ger version på EliteDesk; endoflife.date saknar produkten `odoo`
(därför `github_branch` + `max_age_days` för Odoo, som inte har releaser utan en rullande gren).

## Regler för fynd

| Kind | När | Påminnelse |
|---|---|---|
| `update` | nyare release med samma huvudversion | 7 dagar |
| `major` | nyare huvudversion finns | 30 dagar |
| `eol` | supportslut inom 180 dagar | 30 dagar |
| `stale` | rullande bygge > `max_age_days` efter grenen (Odoo) | 30 dagar |
| `next_branch` | ny huvudgren uppströms (Odoo 20.0) | 90 dagar |
| `git_behind` | serverns checkout ligger efter origin | 3 dagar |
| `drift` (`pyimage`) | `Dockerfile.test` har annan Python än serverns venv (Dependabot spärrad för python) | 14 dagar |
| `pip` | Python-paket med ny huvudversion (max 1 gång/vecka) | 7 dagar |
| `os_apt` | väntande apt-paket (säkerhet → 3 dagar, annars 7), `os_checks.py` | 3/7 dagar |
| `os_reboot` | omstart krävs | 3 dagar |
| `os_driver` | nyare NVIDIA-drivrutin som stödjer kortet (aldrig 590+: Pascal) | 30 dagar |
| `os_eol` | Ubuntu-supportslut inom 180 dagar | 30 dagar |
| `dependabot_alert` | öppen Dependabot-säkerhetsalert, grupperad per paket | kritisk 3 / hög 7 / medel 14 / låg 30 dagar |
| `dependabot_pr` | öppen Dependabot-PR som inte redan nämns i ett alert-fynd | 14 dagar |
| `probe_error` | probe/uppström misslyckas **2 körningar i rad** | 7 dagar |

Samma fynd (`key`) mailas inte igen förrän påminnelsetiden gått. När tjänsten uppdaterats försvinner fyndet och
nyckeln glöms.

## Dependabot (`dependabot.py`)

Läser öppna alerts och Dependabot-PR:ar för alla icke-arkiverade repon under `github_owners` (registry.yaml) via
serverns `gh` (inloggad som FredrikArvas, scope `repo` räcker — ingen extra token). Alerts grupperas per paket
(11 alerts på phpspreadsheet = ett fynd med högsta fixversion och länk till matchande PR). Ingen Claude-bedömning:
allvarlighet och fixversion kommer redan från GitHub. En kritisk alert sätter "KRITISK säkerhetsalert" i mailets ämne.
Repon med avstängda alerts hoppas tyst över. Bara en `dependabot.yml` finns (clio-tools) — övriga repon ger alerts men inga version-PR:ar.
Kör med `--only` hoppar över Dependabot.

## Systemkarta (`sysmap.py`, `topology.yaml`)

`python vwatch.py --systemkarta [--out FIL]` (och varje dagskörning) läser av servern — docker (compose-projekt, image,
portar), systemd (`clio-*` + ollama, timers med schema/nästa/senaste), cron, diskar och modulerna i repot — och skriver
`~/logs/SYSTEMKARTA.md`: en Mermaid-bild + tabeller. **Redigera aldrig kartan för hand**; handskrivna samband (vem pratar
med vem) står i `topology.yaml`, `verified: false` ritas streckat. Sätt `VWATCH_MAP_OUT` för annan utfil (t.ex. i Dropbox).

Avvikelser (kind `drift`, kommer med i dagsmailet): `failed` systemd-enhet (påminnelse 3 d), container som var uppe men
är nere/borta, **ny** container/enhet/timer sedan förra körningen, och körande container som **inte finns i registry.yaml**
(`drift:uncovered`). Första körningen sparar bara en baslinje i state (`inventory`) och ger inga "ny"-fynd. Container som
medvetet saknar bevakning läggs i `systemkarta.ignore:`; en container vars version läses via HTTP anges i `containers: [...]`
på tjänsten i registret så att den räknas som bevakad. `VWATCH_REPO_ROOT` pekar ut repot för modullistan (default: föräldern
till modulen).

## Baslinjen (`baseline.py`, sektionen `baslinje:` i registry.yaml)

Jämför servern med `BASLINJE_ELITEDESK.md` i Dropbox (det som SKA finnas) och lägger avvikelserna i dagsmailet och
göralistan (kind `baslinje`).

- 🔴, ämnet får "LARM från baslinjen", upprepas dagligen: `prod` saknas eller är nere, backup (databaser,
  konfiguration, Neo4j) saknas eller är äldre än 26 h, nattkörningen slutade med fel.
- 🟡: något som körs men inte står i filen, disk över gränsen, failed enhet utanför `clio-*`.
- `test`, `avveckla` och `?` larmar inte för att de saknas eller är nere.

Läses tabellerna `Containrar`, `Tjänster`, `Cron`, `Odoo-databaser` och `Qdrant-samlingar` (kolumnerna `Namn` och
`Klass`, `*` matchar flera). Döps en rubrik om blir det ett larm. Gränsvärdena står i registry.yaml, inte i
tabellen `Krav`. Går något inte att läsa stängs inga baslinjepunkter på göralistan.

## Windows-datorer (`winget_checks.py`, `winget_receive.py`, `client/`)

Varje dator skickar dagligen utskriften från `winget upgrade`; fynden hamnar på samma göralista. Inget
uppgraderas automatiskt. Tyst i mer än 7 dagar ger punkten `winget_stale`. Windows Update och pip ingår inte.
Rena rättningar (samma två första versionsled) räknas men listas inte; `winget upgrade` på datorn visar allt.

Ny dator (kräver Tailscale, winget och OpenSSH-klienten):
1. Kopiera mappen `client/` till datorn och kör `install-winget-report.ps1 -HostName <namn>`.
2. Lägg den utskrivna raden i `~/.ssh/authorized_keys` på servern. `command=…,restrict` gör att nyckeln
   bara kan lämna en rapport och att servern, inte datorn, bestämmer datornamnet.
3. Provkör: `Start-ScheduledTask -TaskName "Clio winget-rapport"`.

Sluta bevaka en dator: ta bort nyckelraden och `data/winget/<namn>.json`.

## Gotchas

- **Flytande taggar** (`qdrant:latest`, `pwpush:latest`) säger inget — versionen läses alltid från tjänsten/labeln.
- **Claude via prenumerationen:** `assess.py` använder `clio-research/claude_runner.py` (`claude -p`, tar bort
  `ANTHROPIC_API_KEY`). Rollen `analyst` har inga verktyg — release notes är extern text och behandlas som data.
  Serverns `~/.claude/CLAUDE.md` (tokenfot, skämt) kan läcka in i svaret; `parse_response` plockar därför ut JSON-listan
  ur svaret. Kvotgräns eller fel ⇒ rapporten skickas ändå, med en rad om att bedömningen saknas.
- **Mailfel** kraschar körningen (exit 1, ping `/fail`) och fynden markeras INTE som rapporterade ⇒ de kommer nästa dygn.
- **Dödmansvakt:** sätt `VWATCH_PING_URL` (healthchecks.io) i `~/19.0/clio-tools/.env`. Pingas efter lyckad körning.
- **GITHUB_TOKEN** (valfri, `.env`) höjer rate limit från 60/h; vi gör ~12 anrop per körning så det behövs normalt inte.
- **Tailscale/ProtonVPN:** körs på servern själv, så ingen påverkan.
- **Ingen ocommittad kod på servern:** ändra i worktree på `19.0`, pytest, push, `git pull --ff-only` på servern.
- Rocket.Chat-proben går mot Tailscale-IP:n (porten är inte bunden till localhost). Byter servern IP → ändra `host:`.

## Begränsningar (v0.1)

- Rapporterar bara; uppgraderar aldrig något.
- Egna Odoo-addons (`clio-odoo-addons`, `odoo_bokio_api`) bevakas inte — det är vår egen kod.
- Matrix/Synapse-proben läser image-label (fungerar så länge imagen har `org.opencontainers.image.version`).
- Docker-imagens digest-pinning (`@sha256`) ändras inte av oss: rapporten säger *att* en ny release finns, inte hur man drar den.

## Göralistan (`ledger.py`)

`data/goralista.json` (utanför git) samlar fynden: `open`, `watching` (ny huvudversion, pip) och `resolved`.
En punkt stängs bara när kontrollen som hittade den (`scope`) lyckats utan att se den. `--only` rör aldrig listan.
Punktens id saknar versionsnummer, så en ny patchrelease är samma punkt. Trasig fil ⇒ körningen kraschar hellre än
skriver över historiken. Mail skickas så länge något är nytt eller öppet. Odoo-modulen `clio_versionwatch`
(repot clio-odoo-addons) speglar filen och visar statistik.

```bash
python vwatch.py --lista
python vwatch.py --notera ID "vad som gjorts"
python vwatch.py --stang ID "varför"      # stäng för hand (t.ex. borttagen tjänst)
```

## OS och rutin

`os_checks.py` bevakar Ubuntu, kärna/omstart och NVIDIA-drivrutinen (sektionen `os:` i registry.yaml). Mailet slutar med sökvägen till göralistan (`goralista:` i registry.yaml) som en session kan köra (`GORALISTA.md`, ligger i denna katalog).
