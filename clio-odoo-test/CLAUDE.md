# clio-odoo-test — CLAUDE.md

Testmiljö för Odoo 19 på samma server som produktionen. Körs på servern.

## Körning

```bash
cd ~/19.0/clio-tools/clio-odoo-test
python make_test_stack.py --bind TAILSCALE-IP           # torrkörning
python make_test_stack.py --bind TAILSCALE-IP --run     # hämtar repon, skriver ~/odoo19-test/
cd ~/odoo19-test/stack && docker compose up -d --build
python -m pytest tests -q
```

Kör med en Python som har PyYAML (`clio-tools/.venv`). Test nås på `http://TAILSCALE-IP:8179`.
Huvudlösenordet står i `~/odoo19-test/stack/secrets.json`.
Ta bort allt: `docker compose down -v` och radera `~/odoo19-test/`.

`~/odoo19-test/sources.json` anger varifrån mappar utan git i prod ska klonas (se docstring).

## ADR: egen stack med isolerat nät (2026-12-31)

**Problem.** Test ska köra mot kopior av riktig data utan att kunna påverka produktion eller omvärld.

**Valt.** Egen compose-stack, genererad ur prods så att listan över mappar finns på ett ställe. Odoo, Postgres
och Neo4j på ett nät med `internal: true` och `gateway_mode_ipv4: isolated` (Docker 28 eller nyare). En nginx
står på båda näten och publicerar porten på Tailscale-adressen. Egna lösenord, tom `odoo.env`.

**Förkastat.**
- Extra container mot prods Postgres: ett fel kan nå prod.
- Bara `internal: true`: provat 2026-12-31, containern nådde då serverns SSH, webb, Samba och clio-service
  via nätets gateway.
- Bara `odoo neutralize`: känner inte till våra integrationer.

**Påverkan.** Test har inget internet. Repon från andra ägare står kvar på prods commit, våra egna följer origin.

## Kontrollera isoleringen efter ändringar i nätet

```bash
python3 check_isolation.py   # på servern, ändrar inget
```

Provar från `odoo19-test-odoo-1` serverns alla adresser och lyssnande portar, övriga containrar (prod
inräknad) och internet, samt att `db` och `neo4j-family` nås. Kontrollerar också att bara `proxy` ligger på
mer än det interna nätet och publicerar en port. Slutkod 0 = isolerad, 1 = läcka, 2 = gick inte att kontrollera.

Gränser: bara TCP, och bara det som körs när kontrollen körs. Namnuppslag rapporteras men räknas inte som läcka.
I ett isolerat nät har servern ingen adress, så en testcontainer kan få `.1`.

## Fylla test med data

```bash
python3 load_test_data.py --db DB [--db DB2]              # torrkörning
python3 load_test_data.py --db DB --run [--replace]       # på servern
```

Kräver `ACCEPTANCE_KEEP_LOGINS` i `clio-tools/.env`. `ODOO_BACKUP_ROOT` anger var säkerhetskopian ligger.
En databas tar några minuter. Kör med `nohup ... > load.log &` så att ett brutet SSH inte tappar utskriften.

## ADR: data ur säkerhetskopian (2026-12-31)

**Problem.** Test behöver riktig data utan att produktionen belastas eller att en halvfärdig kopia kan användas.

**Valt.** Nattens dump och filestore återställs under `<db>_t0` med ägaren `clio_acc_hold`. Därefter
`odoo neutralize`, hemliga systemparametrar och mailservrarnas lösenord tas bort. Skiljer sig en
installerad moduls version från koden i test körs `-u base`, följt av neutralisering och rensning igen
(2027-01-01: en databas uppgraderad i prod efter säkerhetskopian stoppade `odoo shell`). Filestore ligger
under `<db>_t0` tills databasen publiceras. `sanitize.py` byter
lösenord, och databasen får sitt riktiga namn sist. Kräver att `check_isolation.py` går igenom först.
Återanvänder `clio-odoo-acceptans` med containernamnen utbytta, efter kontroll att de hör till testet.

**Förkastat.** Läsa prods databaser direkt: onödig koppling till prod.

**Påverkan.** Datan är upp till ett dygn gammal. Excluderade konton (`admin`, `svc*`, `clio-bot`,
`ACCEPTANCE_KEEP_LOGINS`) har sina prod-lösenord.

**Gränser.** Neo4j säkerhetskopieras inte, så släktträdet är tomt i test. Hemligheter i egna modellers
tabeller rensas inte. Koden i test kan vara nyare än databasen, vilket `uppdatera` (steg 4) ska hantera.

## Flödet: uppdatera, godkänn, driftsätt

```bash
cd ~/19.0/clio-tools/clio-odoo-test
~/19.0/clio-tools/.venv/bin/python release.py uppdatera --run   # hämtar kod till test, -u, neutraliserar
# prova i test
~/19.0/clio-tools/.venv/bin/python release.py godkann --nummer NUMMER --run  # numret skrivs ut av uppdatera
~/19.0/clio-tools/.venv/bin/python deploy.py                    # torrkörning, läs den
~/19.0/clio-tools/.venv/bin/python deploy.py --run              # skriver i produktionen
```

Utan `--run` ändras inget.

Fel i loggen från `-u` stoppar flödet. Fel som fanns redan före uppgraderingen läggs som textbitar, en per
rad, i `~/odoo19-test/known_errors.txt`. De skrivs ut som antal och gäller både test och prod.

## ADR: -u base i stället för ändrade moduler (2027-01-01)

**Problem.** `-u` på bara ändrade moduler lämnade databaser efter: ett nytt beroende installerades inte och
nya modeller i andra moduler saknade tabell. `uppdatera` stannade två gånger samma dag.

**Valt.** I varje databas med en ändrad modul körs `-u base`. Alla moduler beror på `base`, så alla
installerade uppgraderas och nya beroenden installeras. Gäller `uppdatera`, `deploy.py` och
`load_test_data.py`, så att test och produktion gör likadant.

**Förkastat.** Rätta testdatabaserna för hand vid varje stopp.

**Påverkan.** Längre körtid och längre avbrott. Fel i en orörd modul stoppar nu flödet. `deploy.py` kan
installera ett nytt beroende i produktion. Databaser utan någon ändrad modul rörs fortfarande inte.
Versionskontrollen efter `-u` gäller bara de ändrade modulerna.

## ADR: driftsättning av exakta commits (2026-12-31)

**Problem.** Produktionen ska bara få kod som har körts i test.

**Valt.** Ändringar räknas mellan prods commit och testets. `driftsätt` kontrollerar allt först (rätt gren,
inga lokala ändringar i prod, inga commits i prod som saknas i det godkända), dumpar berörda databaser till
`predeploy/`, flyttar med fast-forward till godkänd commit, kör `-u base` i alla databaser som har modulen,
kontrollerar versionen och startar om Odoo sist. Databaser med modulen som inte provats i test pekas ut.

**Förkastat.** `git pull` i prod (tar med det som tillkommit efter provet) och automatisk tillbakarullning
(en halv återställning är svårare att reda ut än ett stopp).

**Påverkan.** Vid fel stannar flödet utan omstart. Tidigare commits och dumpar ligger i `predeploy/`, och
återställningen görs för hand. `predeploy/` gallras inte.

**Gränser.** Mappar utan git i prod (`examensbyran_family_tree`) hanteras för hand. Nya moduler installeras
bara som beroende till en installerad. Ändringar i `Dockerfile` eller compose driftsätts inte. `deploy.py --run` kördes skarpt första gången
2027-01-01. `godkann --run` kräver numret från den `uppdatera` som provats.
Har någon kört `uppdatera` efter det stoppar den och listar vad som tillkommit. Testmiljön delas ändå
av alla sessioner, så det som provas kan skrivas över.
