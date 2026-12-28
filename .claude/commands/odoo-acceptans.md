---
description: Gör en acceptanstestkopia av en Odoo 19-databas från prod
argument-hint: <databas>
---

Gör en acceptanstestkopia av Odoo-databasen `$ARGUMENTS` med
`clio-odoo-acceptans/make_acceptance.py`. Läs modulens CLAUDE.md först.

1. Saknas databasnamn: fråga vilken databas.
2. Synka modulen till servern om den ändrats (serverkopian är ospårad, scp).
3. Kör torrkörningen på servern via SSH (från Bash, inte PowerShell):
   `python3 make_acceptance.py --db <databas>`
4. Visa vilka konton som behåller lösenordet och hur många som byts.
   Påpeka oväntade `svc`-konton och clio-konton.
5. Vänta på ett uttryckligt ja innan `--run`. Finns `<databas>_acc` redan,
   säg att den raderas och fråga om `--replace`.
6. Efter körningen: redovisa resultatet, systemparametrarna som ska granskas
   och om `web.base.url` behöver sättas (`--url`).
7. Kontrollera i loggen (`docker logs odoo19-odoo-1`) att inga fel eller
   cron-jobb syns för kopian.

Skriv aldrig ut lösenord eller parametervärden.
