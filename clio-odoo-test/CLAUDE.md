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

## Kvar (se planen)

Datakopiering (steg 3) och `uppdatera` / `godkänn` / `driftsätt` (steg 4). Neo4j i test har eget lösenord,
så systemparametern i en kopierad databas måste sättas om i steg 3.
