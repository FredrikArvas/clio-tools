# clio-odoo-acceptans — CLAUDE.md

Gör en acceptanstestkopia (`<db>_acc`) av en Odoo 19-databas i produktion.
Körs på servern.

**Avvecklat 2027-01-01:** inga kopior görs längre i produktionens Postgres, och `/odoo-acceptans` är borttaget.
Prova i testmiljön (`clio-odoo-test`). Koden finns kvar eftersom `load_test_data.py` återanvänder den.

## Körning (på servern)

```bash
cd ~/19.0/clio-tools/clio-odoo-acceptans
python3 make_acceptance.py --db DB                      # torrkörning (standard)
python3 make_acceptance.py --db DB --run [--replace] [--suffix _t1] [--url URL]
python3 -m pytest tests -q
```

Kräver `ACCEPTANCE_KEEP_LOGINS` i `clio-tools/.env` (eller i miljön):
kommaseparerade personkonton som behåller lösenordet. `admin` och
inloggningar som börjar med `svc` behålls alltid.

## ADR: kopia med neutralisering och dold databas (2026-12-28)

**Problem.** En kopia av prod får inte kunna skicka eller hämta mail, köra
cron eller släppa in prod-användare.

**Valt.**
1. Databasen skapas med ägaren `clio_acc_hold`. Odoo listar bara databaser
   som ägs av dess egen användare, så cron och webb ser den inte.
2. `pg_dump | pg_restore`, filestore kopieras, `odoo neutralize`.
3. `sanitize.py` via `odoo shell`: slumpade lösenord, API-nycklar, passkeys,
   OAuth och signup-status bort, nytt `database.secret` och `database.uuid`,
   köad mail avbryts. Verifiering innan commit.
4. Ägaren byts till Odoo-användaren först när allt är godkänt.

**Förkastat.**
- Odoos databashanterare (duplicera): kopian syns direkt och prods
  anslutningar kopplas ner.
- Rå SQL för lösenorden: hashningen görs av Odoos egna metoder.
- `user.write({'password': ...})`: mail-modulen köar ett säkerhetsmail per
  användare.
- Lista över undantagna personkonton i koden: repot är publikt.

**Påverkan.** Kopian innehåller riktiga personuppgifter och de undantagna
kontona har kvar sina prod-lösenord, så den ska skyddas som prod.

## Efter `-u` i kopian

En moduluppgradering kan slå på cron igen. Kör då:

```bash
docker exec odoo19-odoo-1 odoo neutralize --config /etc/odoo/odoo.conf -d DB_acc
```

## Öppna punkter

- **clio-bot** behåller lösenordet (beslut 2026-12-28), så att synkjobben kan
  provas mot kopian. Övriga clio-konton får slumpat lösenord.
- **Externa integrationer i egna moduler** (t.ex. `gsf_jubileum`, `clio_reco`,
  `clio_food_recipe`) stängs inte av av `neutralize`. Skriptet listar
  parameternamnen som behöver granskas.
- Första skarpa körningen 2026-12-28 (`afu_archives`, ca 70 s): mailservrar
  och cron avstängda, inga cron-jobb körda i kopian, inget i serverloggen.
- **Åtkomst i webben är inte provad.** `dbfilter = ^%d$` kräver ett värdnamn
  som matchar databasnamnet, och `_acc` innehåller understreck.
- Endast Odoo 19.
