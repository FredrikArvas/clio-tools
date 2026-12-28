# Rutin — så arbetas göralistan av

Själva göralistan är inte den här filen. Den förs av bevakningen i `data/goralista.json`: visa den med `python vwatch.py --lista`, anteckna med `--notera ID "text"`.

## Vad en session får göra
| Utan att fråga, och rapportera | Förbered och vänta på Fredriks OK |
|---|---|
| felsöka, `systemctl daemon-reload`, en omstart av ett fallerat clio-jobb, `git pull --ff-only` när inget lokalt krockar, kod och tester i en gren | uppgraderingar, övriga `sudo`-kommandon, push och driftsättning, radering, allt som rör hemligheter |

Varje rättning ska kunna backas och verifieras, och noteras på punkten. Där avsnitten nedan ger större frihet gäller tabellen. Det schemalagda jobbet utför aldrig åtgärder.

**Så ber du en session:** *"Läs rutinen på EliteDesk, kör `vwatch.py --lista` och arbeta av de öppna punkterna."*
Rutinen ligger i git tillsammans med bevakningen.
Sessionen ska själv hämta fynden (se "1. Hämta fynden"), gå igenom dem **en tjänst i taget** och följa rutinen för just den tjänsten nedan.

## 0. Regler
- Server: `clioadmin@100.107.127.104` (Tailscale; vid ProtonVPN använd LAN-IP 192.168.1.187). Kod i `~/19.0/clio-tools/`.
- Fredrik har sagt att **nedtid är OK** — inga externa användare. Alla tjänster får stoppas och startas om. Servern får startas om.
- **Backup först, alltid** (se per tjänst). Lägg dem i `~/upgrade-backup-<datum>/` på servern. Cron 02:00 (`odoo_backup.sh`, Odoo-databaser + Qdrant + config) och 03:00 (`server-backup.sh`) finns också — kontrollera att senaste körningen lyckades i `/mnt/wde2/Dropbox/backup/elitedeskgpu/cron.log`.
- **Pinna taggar.** Aldrig `:latest` eller digest utan kommentar. Uppgradering = ny tagg i compose/`.env` + `docker compose pull` + `up -d` (inte `docker restart`).
- Ingen ocommittad kod på servern. Compose-filer utanför git: kopiera originalet till backupmappen innan ändring.
- Stoppa bara det du själv startat. Fråga Fredrik innan: radering av gamla containrar/backuper, `sudo`-installationer av tjänster, push till git.
- Efter varje tjänst: verifiera → `python vwatch.py --dry-run --only <namn>` (fyndet ska vara borta) → notera version i berörd `CLAUDE.md`/`CLIO.md` om den nämns.
- Kör inte `vwatch.py --dry-run` oftare än nödvändigt: GitHubs API tillåter 60 anrop/timme utan token och då visar allt "FEL: uppström".

## 1. Hämta fynden
```bash
ssh clioadmin@100.107.127.104
cd ~/19.0/clio-tools/clio-versionwatch
../.venv/bin/python vwatch.py --dry-run --force --no-mail   # alla fynd, ignorerar "redan rapporterat"
```
Mailet "Versionsbevakning <datum>: N nytt" visar samma sak med brådska från Claude-bedömningen. **Prioritera efter brådska**, säkerhet först.

## 2. Rutin per tjänst
| Tjänst | Compose / styrning | Backup före | Verifiera efter |
|---|---|---|---|
| Qdrant | `~/docker/qdrant/docker-compose.yml` (image `qdrant/qdrant:vX.Y.Z`) | Stoppa, `cp -a /mnt/wde2/clio-rag/qdrant_storage` till backupmapp | `curl localhost:6333/` + punktantal per samling (`/collections/<namn>`); 15 samlingar, `vigil_ufo`≈18 220 |
| Synapse / Element / matrix-db | `/opt/matrix/docker-compose.yml` | `docker exec matrix-db-1 pg_dump -U synapse synapse \| gzip` | `curl 100.107.127.104:8008/_matrix/client/versions`, Element på `:8081` |
| Rocket.Chat / MongoDB | `/opt/rocketchat/.env` (`RC_IMAGE`, `MONGO_IMAGE`) | `docker exec rocketchat-mongo-1 mongodump --archive --gzip` | `docker exec rocketchat-mongo-1 mongod --version`; API `:3000/api/info` visar bara major.minor |
| Neo4j | `/opt/odoo/docker-compose.yml` (håll 5.26 LTS, **inte** 2026.x) | tar av volymen `neo4j-data` (stoppa först) | `docker exec odoo-neo4j-1 neo4j --version`. Instans nr 2: `odoo19-neo4j-family-1` (tjänsten `neo4j-family` i `/opt/odoo19/docker-compose.yml`, volym `neo4j-family-data`) |
| Password Pusher | `~/docker/pwpush/docker-compose.yml` | tar av volymen `pwpush_storage` | `curl -I localhost:5100/` (302 till login = OK) |
| SQL Server (ssfta) | `~/docker/ssfta-mssql/docker-compose.yml` + `.env` (innehåller SA-lösenord, chmod 600) | `BACKUP DATABASE SSFTADB ... WITH COMPRESSION, CHECKSUM` via sqlcmd i containern, `docker cp` ut | Tagg `2022-CU<nn>[-GDR<n>]-ubuntu-22.04`; **vänta 2–4 min** (script upgrade mode) innan inloggning; `SELECT SERVERPROPERTY('ProductVersion')`; 72 tabeller i SSFTADB |
| Odoo 19 | `/opt/odoo19/docker-compose.yml`, egenbyggd (`FROM odoo:19`) | `pg_dump -Fc` för **alla** databaser (14 st) från `odoo19-db-1`; `docker tag odoo19-odoo:latest odoo19-odoo:pre-<datum>` | `cd /opt/odoo19 && docker compose build --pull && docker compose up -d odoo`; `odoo --version`; `/web/login?db=examensbyran` ger 200 efter redirect; inga ERROR i loggen. Lägg aldrig backup under `~/clio-odoo-addons/` |
| Ollama | systemd-tjänst, binär i `/usr/local/bin/ollama`, libs `/usr/local/lib/ollama` | `tar czf` av `bin/ollama` + `lib/ollama` | Se avsnitt 3 |
| Postgres odoo19-db / odoo-db | `postgres:15` (EOL 2027-11) | — | Major-uppgradering planeras 2027, inte denna omgång |

## 3. Ollama och GPU (viktigt)
- **Installera** nytt: ladda ner `ollama-linux-amd64.tar.zst` från GitHub-releasen, **verifiera sha256 mot `sha256sum.txt`**, `systemctl stop ollama`, backa upp gamla filer, `tar -I zstd -xf ... -C /usr/local`, `systemctl start ollama`.
- Kortet (GTX 1050 Ti, Pascal) körs via **Vulkan**, inte CUDA: drivrutin 555 är för gammal (Ollama-CUDA kräver ≥570). Drop-in `/etc/systemd/system/ollama.service.d/gpu.conf` sätter `OLLAMA_LLM_LIBRARY=vulkan`, slår på persistence mode (`ExecStartPre=-+/usr/bin/nvidia-smi -pm 1`, **`+` = som root**) och längre starttid.
- Efter boot faller Ollama ofta tillbaka till CPU (GPU-sökningen har 30 s timeout under uppstartslast). `ollama-gpu-check.service` (script `/usr/local/sbin/ollama-gpu-check.sh`) väntar 180 s, väntar tills load < 3 och startar om Ollama upp till 10 gånger tills GPU hittas. Logg: `journalctl -t ollama-gpu-check -b`.
- **Alltid testa efteråt:** `ollama ps` ska visa `100% GPU` och `qwen2.5:3b` ge ~30+ tokens/s (CPU ≈ 12). Testa även `bge-m3` (embeddings) och vigil-sammanfattning.

## 4. Operativsystem och NVIDIA
- **Ubuntu 24.04 LTS** (support till 2029-05, ESM/Livepatch via Ubuntu Pro). Bevakas av `os_checks.py`: väntande apt-paket, omstart krävs, supportslut.
- **apt-uppgradering:** `sudo DEBIAN_FRONTEND=noninteractive apt-get upgrade -y`. OBS: `needrestart` startar om `clio-vigil.service` och **blockerar** tills vigil-pipelinen är klar (kan ta >10 min, och avbryter en pågående körning). Kör därför när vigil är tom (`systemctl list-jobs`), eller i bakgrunden. Docker-paketen (`docker-ce`, `containerd.io`) startar om alla containrar — det går bra, alla har `restart: unless-stopped`.
- **Omstart:** kärna/libs som kräver det visas som "omstart krävs". Efter omstart: alla 12 containrar ska vara `Up` (`docker ps`), `ollama-gpu-check` ska ha landat på GPU.
- **NVIDIA-drivrutin 555 → 580.** Kortet är Pascal: **580 är sista grenen som stödjer det, 590+ gör kortet obrukbart — installera aldrig dem.** Rutin:
  1. Fråga Fredrik (kräver omstart och kan i värsta fall ge svart skärm/inget GPU).
  2. `sudo apt-get install nvidia-driver-580` (paketet `nvidia-dkms-580` byggs för kärnan), `sudo reboot`.
  3. Verifiera `nvidia-smi` (Driver Version 580.x). Om det fungerar: testa Ollama med CUDA (ta bort `OLLAMA_LLM_LIBRARY=vulkan` ur `gpu.conf`, `daemon-reload`, restart, kolla `inference compute` i `journalctl -u ollama`). Fungerar CUDA stabilt kan `ollama-gpu-check` behållas som skyddsnät.
  4. Rollback: `sudo apt-get install nvidia-driver-555 nvidia-dkms-555` + omstart.

## 5. Efter att allt är gjort
- [ ] Kör `vwatch.py --dry-run --force --no-mail` — inga fynd kvar (förutom medvetna "major"-fynd, se nedan).
- [ ] Uppdatera versioner i berörda `CLAUDE.md`/`CLIO.md`.
- [ ] Rapportera till Fredrik: vad som uppgraderats, vad som hoppats över och varför, och allt som ska rensas.

## 6. Öppna punkter (kräver Fredrik)
- [ ] **Timer för bevakningen** (sudo): `sudo cp deploy/clio-versionwatch.{service,timer} /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl enable --now clio-versionwatch.timer` (dagligen 06:45). Utan timer kommer inget mail.
- [ ] NCC: kodord `vwatch` + rad i Projektmasterlistan, `CLIO.md`.
- [ ] Valfritt: `VWATCH_PING_URL` i `~/19.0/clio-tools/.env`.
- [ ] **Push** av serverns lokala commits i `clio-tools` (probes för SQL Server/Rocket.Chat, `os_checks.py`) — annars divergerar servern från origin.
- [ ] **Rensa** (efter Fredriks OK): `~/upgrade-backup-20261222`, gamla stoppade containrar (`qdrant_old_*`, `ssfta-mssql_old_*`, `odoo-odoo-1`, `hth-*`), Odoo-imagen `odoo19-odoo:pre-20261222`, `/mnt/wde2/clio-rag/backup_pre1.21`.
- [ ] Port 1433 (SQL Server) lyssnar på alla gränssnitt — överväg `127.0.0.1:1433` eller Tailscale-IP.
- [ ] Ny huvudversion finns men är **inte aktuell nu**: PostgreSQL 19, MongoDB 9, SQL Server 2025, Neo4j 2026.x, Odoo 20.0. Postgres 15 (`odoo19-db-1`, `odoo-db-1`) har supportslut 2027-11 — planera major-uppgradering under 2027.
- [ ] 24 Python-paket i `clio-tools/.venv` har ny huvudversion (anthropic, pillow, protobuf …) — rapporteras veckovis, hör inte till denna lista.

## 7. Kända fallgropar (lärt 2026-12-22)
- SSH + `docker exec … sh -c "…"` med citationstecken: skriv SQL/skript till fil och `docker cp`, citera inte i kommandoraden.
- `sqlcmd` i SQL Server-containern ligger i `/opt/mssql-tools18/bin/sqlcmd` och kräver `-C`.
- Password Pusher-taggar saknar `v` (`2.20.3`, inte `v2.20.3`).
- Rocket.Chats `/api/info` visar bara `9.1` — verifiera patchversion via image-taggen (versionwatch gör det nu).
- `docker compose` för matrix/rocketchat/odoo: ändra bara `image:`/`.env`, rör inte volymer.

## 8. Servicekonton och hemligheter (standard för alla nya tjänster, beslutat 2026-12-23)
- **Ett servicekonto per syfte**, `svc-<kund>-<syfte>` (t.ex. `svc-uap-harvest`). Aldrig Fredriks personliga konto i automatik.
- **En egen grupp per modul** med exakt det kontot behöver, definierad i modulens `security/` (XML-grupp + rader i `ir.model.access.csv`), inte som handklick i Odoo. Mall: `clio_uap/security/uap_security.xml` (grupp `group_uap_harvest`: läsa + skapa, ingen ändring/radering/admin). Verifiera efteråt med `check_access` som kontot och ett provskapande i `odoo shell` som rullas tillbaka.
- **Hemligheter ligger bara i serverns minne** (`/run/clio-secrets/<namn>`, tmpfs). Huvudposten finns i lösenordsvalvet (RoboForm, mapp "Clio servicekonton"). Efter omstart/strömavbrott: kör `clio-core/clio-unseal.ps1` från din dator. Skripten läser med `clio_core.vault.get_secret(namn)` och stoppar tydligt när servern är förseglad. Aldrig i `.env`, aldrig i git, aldrig i logg.
- Ny hemlighet: en rad i `clio-core/secrets.list` (bara namnet). Systemd-tjänsten får `ConditionPathExists=/run/clio-secrets/<namn>` och en `.path`-enhet (`PathChanged=`) som startar jobbet vid upplåsning (mall: `clio-uap/systemd/`).
- Versionbevakningen larmar HÖG (`os_sealed`) när hemligheter i `secrets.list` saknas.
- Fallgrop: PowerShell 5.1 lägger BOM/CRLF på text som pipas till ssh. `clio-unseal.ps1` skickar därför base64, och `get_secret` tål BOM.
- Kvar att migrera: ~25 andra `clio-uap`-skript (enrich, bible, quality m.fl.) och rot-`.env` läser fortfarande `ODOO_PASSWORD` i klartext. Därefter rotera det gamla lösenordet (har legat i klartext och i Dropbox-backuper).
