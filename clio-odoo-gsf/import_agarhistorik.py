"""
import_agarhistorik.py - Skriver tidigare ägare (former_owner) från granskningsfilen till Odoo.

Körs i Odoo-skalet, mot vald databas (testa mot kopia först):
    docker exec -i odoo19-odoo-1 odoo shell -d <db> --no-http < import_agarhistorik.py
Miljövariabler: AGAR_CSV (sökväg i containern), AGAR_COMMIT=1 för att spara (annars rollback).

Endast rader med Status = tidigare skrivs. Nuvarande ägare rörs inte.
Idempotent: hoppar över rad om (fastighet, partner, former_owner, date_from) redan finns.
"""
import csv
import os
from collections import Counter

CSV_PATH = os.environ.get("AGAR_CSV", "/tmp/agarhistorik_granskning.csv")
COMMIT = os.environ.get("AGAR_COMMIT") == "1"

Prop = env["property.property"]
Stake = env["property.stakeholder"]
Partner = env["res.partner"]
tag = env["res.partner.category"].search([("name", "=", "GSF:TidigareAgare")], limit=1) \
    or env["res.partner.category"].create({"name": "GSF:TidigareAgare"})

props = Prop.search([])
by_suffix = {}
for p in props:
    by_suffix.setdefault((p.code or "").split()[-1] if p.code else "", []).append(p)

with open(CSV_PATH, encoding="utf-8-sig", newline="") as fh:
    rows = [r for r in csv.DictReader(fh, delimiter=";") if r["Status"] == "tidigare"]

group = Counter((r["Fastighet"], r["Försäljning senast"]) for r in rows)
stats = Counter()
for r in rows:
    cands = by_suffix.get(r["Fastighet"], [])
    if len(cands) != 1:
        stats["fastighet_saknas_eller_tvetydig"] += 1
        print("SKIP fastighet", r["Fastighet"], len(cands))
        continue
    prop = cands[0]
    partner = Partner.search([("name", "=ilike", r["Namn"])], limit=1)
    if not partner:
        partner = Partner.create({"name": r["Namn"], "category_id": [(4, tag.id)]})
        stats["partner_skapad"] += 1
    vals = {
        "partner_id": partner.id, "property_id": prop.id, "partner_status": "former_owner",
        "percentage": round(100 / group[(r["Fastighet"], r["Försäljning senast"])], 2),
        "date_from": r["Sågs först"], "date_from_precision": "interval",
        "date_from_earliest": r["Förvärv tidigast"] or False,
        "date_to": r["Sågs sist"], "date_to_precision": "interval",
        "date_to_latest": r["Försäljning senast"],
        "source": "snapshot", "source_ref": r["Källa"],
    }
    if Stake.search_count([("property_id", "=", prop.id), ("partner_id", "=", partner.id),
                           ("partner_status", "=", "former_owner"), ("date_from", "=", vals["date_from"])]):
        stats["finns_redan"] += 1
        continue
    Stake.create(vals)
    stats["skapad"] += 1

print("RESULTAT", dict(stats))
if COMMIT:
    env.cr.commit()
    print("COMMIT")
else:
    env.cr.rollback()
    print("ROLLBACK (dry)")
