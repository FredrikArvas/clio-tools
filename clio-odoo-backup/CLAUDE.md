# clio-odoo-backup — CLAUDE.md

Tillägg till nattbackupen på servern (`~/odoo_backup.sh`, ligger inte i git). Körs på servern.

## ADR: koden sparas med datan, längre historik (2027-01-01)

**Problem.** Efter ett angrepp (t.ex. ransomware) måste data och kod från en tidpunkt före intrånget
kunna återställas. Backupen höll en vecka och sparade ingen modulkod.

**Valt.** `backup_code.py` packar varje mapp som Odoo monterar under `/mnt/` (`code/`, ny fil bara när
innehållet ändrats), sparar Odoo-imagen när den byggts om (`images/`) och skriver
`postgres/<datum>/versions.json`. `prune_backups.py` behåller 7 dagar, 5 veckor och 12 månader.

**Förkastat.**
- Bara commit-nummer: förutsätter att GitHub finns kvar och saknar mappar utan git och lokala ändringar.
- `git bundle`: samma brister för mappar utan git.
- Att uppgradera gamla dumpar till ny kod (`-u`): gör en återställning till ett nytt, oprovat läge.

**Påverkan.** Imagen tar ca 0,7 GB per ombyggnad. Databasdumpar, och därmed personuppgifter som raderats
i Odoo, finns kvar i upp till 12 månader.

**Gränser.** Servern kan fortfarande radera sina egna kopior; en kopia utom räckhåll återstår att bygga.
`.env` och nyckelfiler sparas inte med koden. Filer som `.gitignore` utesluter sparas inte.
Återställning i sin helhet är inte provad.

## Inkoppling i ~/odoo_backup.sh

Efter Neo4j-steget:

```bash
TOOLS="$HOME/19.0/clio-tools/clio-odoo-backup"
code_status=0
python3 "$TOOLS/backup_code.py" --root "$BACKUP_ROOT" --date "$DATE" 2>&1 | tee -a "$LOG" || code_status=1
```

De fyra `find ... -mtime`-raderna ersätts med:

```bash
python3 "$TOOLS/prune_backups.py" --root "$BACKUP_ROOT" --run 2>&1 | tee -a "$LOG" || code_status=1
```

Före `=== Backup klar ===`:

```bash
if [ "$code_status" != 0 ]; then
    log "=== Backup klar, men kod eller gallring MISSLYCKADES ==="
    exit 1
fi
```

## Återställning till ett tidigare datum

1. Välj ett datum före intrånget och läs `postgres/<datum>/versions.json`.
2. Ladda imagen: `gunzip -c images/<archive> | docker load`.
3. Packa upp varje `code/<archive>` till mappen i `source`.
4. Återställ konfigurationen ur `config/<datum>/`, sätt nya lösenord och nycklar.
5. Läs in dumparna och filestore. Kör **inte** `-u`.

## Tester

```bash
python -m pytest clio-odoo-backup/tests -q
```
