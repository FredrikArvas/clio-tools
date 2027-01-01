# clio-git-spegel

Nattlig spegling av privata GitHub-repon. Skrivs historiken om på GitHub sparas
det gamla värdet under `refs/bevarat/<tid>/`, och loggen får raden `OMSKRIVEN`.
Raderade grenar ligger kvar i speglingen.

## Drift (EliteDesk)

- Skript: `~/scripts/github_spegel.py` (kopieras dit för hand)
- Körs 04:00 via clioadmins crontab
- Speglar: `/mnt/wde2/github-spegel/<ägare>/<repo>.git`, utanför Dropbox
- Logg: `~/logs/github-spegel.log`
- Miljövariabler: se skriptets huvud

## Återställa

```sh
git -C /mnt/wde2/github-spegel/<ägare>/<repo>.git for-each-ref refs/bevarat
git clone /mnt/wde2/github-spegel/<ägare>/<repo>.git
```
