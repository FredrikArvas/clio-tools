"""
sync_vagfas.py - Synkar Vägfas ägarförteckning till Odoo (Vägfas är sanningen).

  - Ägare upsertas på ref = "gsf-{Unikt ID}" (samma nyckel som sync_agare.py).
  - Innehav som inte längre finns i Vägfas AVSLUTAS (date_to, status former_owner).
    Ägaren ligger kvar i Odoo, utan innehav. Ingenting raderas.
  - Rör bara öppna legal_owner-innehav för partners med gsf-ref.
  - Rader med 0 % andel och "fullmakt" i adressen är noteringar om stående
    fullmakter, inte ägare. De hoppas över och listas.
  - Övriga innehav med 0 % är anhöriga till fastigheten utan eget ägande. De
    ligger kvar på fastigheten med status Släkt och räknas inte som ägare.

Kräver modulen gsf_property_history (date_from/date_to på property.stakeholder).

Med --rostlangd synkas även andelstal (property.property.gsf_andelstal) och
medlemmar (gsf.medlem) ur Vägfas röstlängd för andelstalsmetoden. Det kräver
modulen gsf_stamma, och att kontot är med i gruppen Stämmofunktionär.
Exportera röstlängden samma dag som ägarförteckningen.

    python sync_vagfas.py <Ägarförteckning.xlsx> --db <db>            # torrkörning mot Odoo
    python sync_vagfas.py <Ägarförteckning.xlsx> --db <db> --skriv    # skriver
    python sync_vagfas.py <ny.xlsx> --jamfor <gammal.xlsx>            # utan Odoo
    python sync_vagfas.py <Ägarförteckning.xlsx> --db <db> --rostlangd <Andelstal.xlsx>
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from pathlib import Path

import openpyxl

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent.parent))

# Avslutas fler än så här stor andel av de öppna innehaven krävs --tvinga
# (skydd mot fel fil eller fel fastighetsbeteckningar i Odoo).
MAX_ANDEL_AVSLUT = 0.15

ANDELSTAL_KOLUMN = "Andelstal GSF Guldboda vägsamfällighet"
BETECKNING = re.compile(r"\d+:\d+")


def _clean(val) -> str:
    return "" if val is None else str(val).strip()


def parse_pct(s: str) -> float:
    """'33,33%' -> 33.33. Tom sträng -> 0.0. Ogiltigt värde ger ValueError."""
    s = s.strip().rstrip("%").replace(",", ".")
    return round(float(s), 2) if s else 0.0


def innehav(row: dict) -> dict[str, float]:
    """{fastighetsbeteckning: andel i procent} för en rad i ägarförteckningen."""
    fast = _clean(row.get("Fastigheter")).split("\n")
    andel = _clean(row.get("Ägarandel")).split("\n")
    return {f.strip(): parse_pct(andel[i] if i < len(andel) else "")
            for i, f in enumerate(fast) if f.strip()}


def read_owners(path: str) -> dict[str, dict]:
    """{ref: rad} ur ägarförteckningen."""
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    rows = list(wb.worksheets[0].iter_rows(values_only=True))
    wb.close()
    headers = [_clean(h) for h in rows[0]]
    missing = {"Unikt ID", "Fastigheter", "Ägarandel"} - set(headers)
    if missing:
        sys.exit(f"Inte en ägarförteckning, saknar kolumner: {', '.join(sorted(missing))}")
    owners = {}
    for r in rows[1:]:
        row = dict(zip(headers, r))
        if row.get("Unikt ID"):
            # Ägarförteckningen saknar kolumnen "Namn" (fanns i ÄgareDetaljerad).
            row["Namn"] = _clean(row.get("Namn")) or \
                f"{_clean(row.get('Förnamn'))} {_clean(row.get('Efternamn'))}".strip()
            if not row["Namn"]:
                sys.exit(f"Ägare utan namn, Unikt ID {row['Unikt ID']}")
            if is_proxy_note(row):
                print(f"  FULLMAKTSRAD, hoppas över: {row['Namn']}, "
                      f"{', '.join(innehav(row))}: {_clean(row.get('Gatuadress'))}")
                continue
            owners[f"gsf-{row['Unikt ID']}"] = row
    return owners


def is_proxy_note(row: dict) -> bool:
    """En extrarad i Vägfas som bara noterar en stående fullmakt."""
    adress = " ".join(_clean(row.get(k)) for k in ("Gatuadress", "c/o", "Adress")).lower()
    andelar = innehav(row).values()
    return "fullmakt" in adress and not any(andelar)


def removal_date(row: dict, beteckning: str, default: str) -> str:
    """Datum ur noteringen 'Borttagen från <fastighet>, ÅÅÅÅ-MM-DD ...'."""
    m = re.search(rf"Borttagen från {re.escape(beteckning)}, (\d{{4}}-\d{{2}}-\d{{2}})",
                  _clean(row.get("Egna noteringar")) if row else "")
    return m.group(1) if m else default


def plan(wanted: dict, current: dict) -> tuple[list, list, list]:
    """Diff på {(ref, beteckning): andel}. Ger (nya, ändrade, avslutade) nycklar."""
    new = sorted(wanted.keys() - current.keys())
    ended = sorted(current.keys() - wanted.keys())
    changed = sorted(k for k in wanted.keys() & current.keys()
                     if abs(wanted[k] - current[k]) >= 0.01)
    return new, changed, ended


def anhorig_holdings(owners: dict) -> set:
    """{(ref, beteckning)} med uttryckligen 0 % andel. Tom andel räknas som ägare."""
    result = set()
    for ref, row in owners.items():
        andel = _clean(row.get("Ägarandel")).split("\n")
        for i, (f, pct) in enumerate(innehav(row).items()):
            if pct == 0 and i < len(andel) and andel[i].strip():
                result.add((ref, f))
    return result


def wanted_holdings(owners: dict) -> dict:
    """Ägarinnehaven. Anhöriga (0 %) är inte med."""
    anhoriga = anhorig_holdings(owners)
    return {(ref, f): pct for ref, row in owners.items() for f, pct in innehav(row).items()
            if (ref, f) not in anhoriga}


def read_anhoriga(Stakeholder, ref_by_partner: dict, code_by_property: dict) -> dict:
    """{(ref, beteckning): [(id, från synken)]} för öppna innehav med status Släkt."""
    result = {}
    for s in Stakeholder.search_read(
            [("date_to", "=", False), ("partner_status", "=", "slakt")],
            ["partner_id", "property_id", "source_ref"]):
        ref = ref_by_partner.get(_id(s["partner_id"]))
        code = code_by_property.get(_id(s["property_id"]))
        if ref and code:
            fran_synken = str(s.get("source_ref") or "").startswith("Vägfas")
            result.setdefault((ref, code), []).append((s["id"], fran_synken))
    return result


def print_plan(owners, wanted, current, new, changed, ended):
    def who(ref):
        row = owners.get(ref, {})
        return f"{_clean(row.get('Förnamn'))} {_clean(row.get('Efternamn'))}".strip() or ref

    for ref, f in ended:
        print(f"  AVSLUTA  {f:20} {who(ref)}")
    for ref, f in new:
        print(f"  NYTT     {f:20} {who(ref)} {wanted[ref, f]:g}%")
    for ref, f in changed:
        print(f"  ANDEL    {f:20} {who(ref)} {current[ref, f]:g}% -> {wanted[ref, f]:g}%")
    print(f"\n{len(new)} nya, {len(changed)} ändrade andelar, {len(ended)} avslutade innehav")


def read_rostlangd(path: str) -> tuple[dict[str, float], list[tuple[str, ...]]]:
    """({beteckning: andelstal}, [fastigheterna per medlem]) ur Vägfas röstlängd.

    Filen har summa- och sidfotsrader. Varje rad före totalraden måste vara en
    fastighet. En fil direkt från Vägfas har totalraden som en formel utan sparat
    värde; har filen ett värde (sparad i Excel) kontrolleras andelstalen mot det.
    """
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    missing = {"Röstlängd", "Omröstning"} - set(wb.sheetnames)
    if missing:
        sys.exit(f"Inte en röstlängd, saknar flik: {', '.join(sorted(missing))}")
    sheets = {n: list(wb[n].iter_rows(values_only=True)) for n in ("Röstlängd", "Omröstning")}
    wb.close()

    def columns(sheet, *names):
        headers = [_clean(h) for h in sheets[sheet][0]]
        saknas = [n for n in names if n not in headers]
        if saknas:
            sys.exit(f"Fliken {sheet} saknar kolumn: {', '.join(saknas)}")
        return [headers.index(n) for n in names]

    andelstal, total, summarad = {}, None, False
    f, a = columns("Röstlängd", "Fastighet", ANDELSTAL_KOLUMN)
    for r in sheets["Röstlängd"][1:]:
        namn = _clean(r[f])
        if namn == "Summa":
            total, summarad = r[a], True
            break
        if not BETECKNING.search(namn):
            if namn or r[a] not in (None, ""):
                sys.exit(f"Okänd rad i röstlängden före totalraden: '{namn}'")
        else:
            if namn in andelstal:
                sys.exit(f"Fastigheten står två gånger i röstlängden: {namn}")
            andelstal[namn] = round(float(r[a] or 0), 4)
    if not summarad:
        sys.exit("Röstlängden saknar totalraden 'Summa', filen kan vara avkortad.")
    if total is not None and abs(sum(andelstal.values()) - total) > 0.001:
        sys.exit(f"Andelstalen summerar till {sum(andelstal.values()):g}, "
                 f"men filens totalrad säger {total:g}.")

    medlemmar, sedda = [], set()
    (f,) = columns("Omröstning", "Fastighet")
    for r in sheets["Omröstning"][1:]:
        namn = tuple(sorted(d.strip() for d in _clean(r[f]).split(",") if BETECKNING.search(d)))
        if not namn:
            continue
        if sedda & set(namn):
            sys.exit(f"Fastighet hos två medlemmar: {', '.join(sorted(sedda & set(namn)))}")
        sedda |= set(namn)
        medlemmar.append(namn)
    if sedda != set(andelstal):
        sys.exit("Flikarna Röstlängd och Omröstning har olika fastigheter: "
                 + ", ".join(sorted(sedda ^ set(andelstal))))
    return andelstal, medlemmar


def wanted_members(medlemmar: list, wanted: dict) -> dict:
    """{(fastigheter, ägar-ref): fastigheter}. Ägarna tas ur innehaven, inte ur namnen."""
    agare = {}
    for ref, code in wanted:
        agare.setdefault(code, set()).add(ref)
    utan = sorted(c for m in medlemmar for c in m if c not in agare)
    if utan:
        sys.exit("I röstlängden men utan ägare i ägarförteckningen: " + ", ".join(utan))
    return {(frozenset(m), frozenset().union(*(agare[c] for c in m))): m for m in medlemmar}


def plan_rostlangd(env, path: str, wanted: dict, ref_by_partner: dict) -> dict:
    """Läser filen och Odoo och skriver ut vad som skulle ändras. Ändrar inget."""
    Medlem = env["gsf.medlem"]
    Property = env["property.property"]
    if not has_field(Medlem, "name"):
        sys.exit("Kan inte läsa gsf.medlem: är gsf_stamma installerad och "
                 "kontot med i gruppen Stämmofunktionär?")
    andelstal, medlemmar = read_rostlangd(path)
    nya = wanted_members(medlemmar, wanted)
    saknas = sorted({code for _, code in wanted} - set(andelstal))

    properties = Property.search_read([], ["code", "gsf_andelstal"])
    code_by_property = {p["id"]: p["code"] for p in properties}
    nuvarande = {p["code"]: p.get("gsf_andelstal") or 0.0 for p in properties}
    andras = {c: v for c, v in andelstal.items()
              if c not in nuvarande or abs(nuvarande[c] - v) >= 0.0001}

    finns = {}
    for m in Medlem.search_read([("active", "=", True)], ["property_ids", "partner_ids", "date_from"]):
        key = (frozenset(code_by_property.get(i) for i in m["property_ids"]),
               frozenset(ref_by_partner.get(i, f"id:{i}") for i in m["partner_ids"]))
        finns[key] = m
    skapas = sorted(nya.keys() - finns.keys(), key=lambda k: nya[k])
    avslutas = [finns[k] for k in finns.keys() - nya.keys()]

    print(f"\nRöstlängd: {len(andelstal)} fastigheter, {len(medlemmar)} medlemmar, "
          f"andelstal {sum(andelstal.values()):g}")
    print(f"{len(andras)} andelstal ändras, {len(skapas)} medlemmar skapas, "
          f"{len(avslutas)} avslutas")
    if saknas:
        print("  VARNING ägda fastigheter som saknas i röstlängden: " + ", ".join(saknas))
    return {"andras": andras, "nya": nya, "skapas": skapas, "avslutas": avslutas,
            "antal": len(finns), "saknas": saknas}


def check_rostlangd(p: dict, force: bool) -> None:
    if force:
        return
    if p["saknas"]:
        sys.exit("\nAVBRUTET: röstlängden täcker inte alla ägda fastigheter. Exportera båda "
                 "filerna samma dag, eller kör med --tvinga.")
    if p["antal"] and len(p["avslutas"]) > MAX_ANDEL_AVSLUT * p["antal"]:
        sys.exit(f"\nAVBRUTET: {len(p['avslutas'])} av {p['antal']} medlemmar skulle avslutas. "
                 "Kontrollera fil och databas, eller kör med --tvinga.")


def write_rostlangd(env, p: dict, partner_by_ref: dict, export_date: str) -> None:
    from sync_agare import _upsert_property

    Medlem = env["gsf.medlem"]
    Property = env["property.property"]
    property_ids = {}

    def property_id(code):
        if code not in property_ids:
            property_ids[code], _ = _upsert_property(Property, code)
        return property_ids[code]

    for code, value in p["andras"].items():
        Property.write([property_id(code)], {"gsf_andelstal": value})
    for m in p["avslutas"]:
        Medlem.write([m["id"]], {
            "active": False,
            "date_to": max(export_date, str(m.get("date_from") or export_date)),
        })
    for key in p["skapas"]:
        Medlem.create({
            "property_ids": [(6, 0, [property_id(c) for c in p["nya"][key]])],
            "partner_ids": [(6, 0, sorted(partner_by_ref[r] for r in key[1]))],
            "date_from": export_date,
        })


def _id(v) -> int:
    if isinstance(v, (list, tuple)):
        return v[0]
    return v.id if hasattr(v, "id") else int(v)


def has_field(model, name: str) -> bool:
    try:
        model.search_read([("id", "=", 0)], [name])
        return True
    except Exception:
        return False


def sync(env, owners: dict, export_date: str, write: bool, force: bool = False,
         rostlangd: str | None = None) -> None:
    Partner = env["res.partner"]
    Property = env["property.property"]
    Stakeholder = env["property.stakeholder"]

    partners = Partner.search_read([("ref", "=like", "gsf-%")], ["ref", "user_ids"])
    ref_by_partner = {p["id"]: p["ref"] for p in partners}
    # Kontakter med Odoo-konto får bara ändras av en kontoadministratör.
    # Synken rör inte deras uppgifter, men deras innehav synkas som vanligt.
    with_user = {p["ref"] for p in partners if p.get("user_ids")}
    code_by_property = {p["id"]: p["code"] for p in Property.search_read([], ["code"])}

    current, record = {}, {}
    for s in Stakeholder.search_read(
            [("date_to", "=", False), ("partner_status", "=", "legal_owner")],
            ["partner_id", "property_id", "percentage"]):
        ref = ref_by_partner.get(_id(s["partner_id"]))
        code = code_by_property.get(_id(s["property_id"]))
        if not ref or not code:
            continue  # inlagt på annat sätt än via Vägfas, lämnas orört
        if (ref, code) in current:
            print(f"  VARNING dubbelt öppet innehav: {ref} {code}")
        current[ref, code] = s["percentage"] or 0.0
        record.setdefault((ref, code), []).append(s["id"])

    wanted = wanted_holdings(owners)
    new, changed, ended = plan(wanted, current)
    anhoriga = anhorig_holdings(owners)
    finns = read_anhoriga(Stakeholder, ref_by_partner, code_by_property)
    # Ett ägarinnehav som blivit 0 % görs om till Släkt, det är ingen försäljning.
    gors_om = [k for k in ended if k in anhoriga]
    ended = [k for k in ended if k not in anhoriga]
    nya_anhoriga = sorted(anhoriga - finns.keys() - set(gors_om))
    # Bara det synken själv lagt in avslutas; släkt inlagd för hand lämnas.
    slutade = [i for k, rader in finns.items() if k not in anhoriga
               for i, fran_synken in rader if fran_synken]
    print_plan(owners, wanted, current, new, changed, ended)
    print(f"Anhöriga (0 %): {len(gors_om)} ägarinnehav görs om, {len(nya_anhoriga)} läggs till, "
          f"{len(slutade)} avslutas")
    # Allt läses och kontrolleras innan något skrivs.
    roster = plan_rostlangd(env, rostlangd, wanted, ref_by_partner) if rostlangd else None

    if not write:
        print("\nTORRKÖRNING: inget skrivet. Lägg till --skriv för att skriva.")
        return
    if current and len(ended) > MAX_ANDEL_AVSLUT * len(current) and not force:
        sys.exit(f"\nAVBRUTET: {len(ended)} av {len(current)} innehav skulle avslutas. "
                 "Kontrollera fil och databas, eller kör med --tvinga.")
    if roster:
        check_rostlangd(roster, force)

    from sync_agare import (_build_partner_vals, _get_country_se, _get_or_create_tag,
                            _upsert_partner, _upsert_property, GSF_TAG)
    country_id = _get_country_se(env)
    tag_id = _get_or_create_tag(env, GSF_TAG)
    partner_by_ref = {ref: pid for pid, ref in ref_by_partner.items()}
    split_names = has_field(Partner, "firstname")
    for ref, row in owners.items():
        if ref in with_user:
            print(f"  OBS har Odoo-konto, kontaktuppgifter orörda: {row['Namn']}")
            continue
        partner_by_ref[ref], _ = _upsert_partner(Partner, row, country_id, tag_id)
        # Med OCA partner_firstname gissar Odoo uppdelningen ur "name". Vägfas vet
        # den redan, så skriv delarna direkt för personer.
        if split_names and _clean(row.get("Typ")) == "Fysisk person":
            Partner.write([partner_by_ref[ref]], {
                "firstname": _clean(row.get("Förnamn")),
                "lastname": _clean(row.get("Efternamn")),
            })

    for ref, code in ended:
        for rec_id in record[ref, code]:
            Stakeholder.write([rec_id], {
                "date_to": removal_date(owners.get(ref), code, export_date),
                "date_to_precision": "approx",
                "partner_status": "former_owner",
            })
    source_ref = f"Vägfas ägarförteckning {export_date}"
    for key in gors_om:
        for rec_id in record[key]:
            Stakeholder.write([rec_id], {"partner_status": "slakt", "percentage": 0.0,
                                         "source": "snapshot", "source_ref": source_ref})
    for rec_id in slutade:
        Stakeholder.write([rec_id], {"date_to": export_date, "date_to_precision": "approx"})
    for ref, code in nya_anhoriga:
        property_id, _ = _upsert_property(Property, code)
        Stakeholder.create({
            "property_id": property_id,
            "partner_id": partner_by_ref[ref],
            "percentage": 0.0,
            "partner_status": "slakt",
            "source": "snapshot",
            "source_ref": source_ref,
        })
    for key in changed:
        for rec_id in record[key]:
            Stakeholder.write([rec_id], {"percentage": wanted[key]})
    for ref, code in new:
        property_id, _ = _upsert_property(Property, code)
        Stakeholder.create({
            "property_id": property_id,
            "partner_id": partner_by_ref[ref],
            "percentage": wanted[ref, code],
            "partner_status": "legal_owner",
            "source": "snapshot",
            "source_ref": source_ref,
        })
    if roster:
        write_rostlangd(env, roster, partner_by_ref, export_date)
    print(f"\nSkrivet. {len(owners.keys() - with_user)} ägare uppdaterade.")


def main(argv=None):
    p = argparse.ArgumentParser(description="Synka Vägfas ägarförteckning till Odoo")
    p.add_argument("xlsx")
    p.add_argument("--jamfor", help="Äldre ägarförteckning; jämför utan Odoo")
    p.add_argument("--db")
    p.add_argument("--rostlangd", help="Vägfas röstlängd (andelstalsmetoden) för andelstal och medlemmar")
    p.add_argument("--url")
    p.add_argument("--datum", help="Exportdatum ÅÅÅÅ-MM-DD (annars ur filnamnet)")
    p.add_argument("--skriv", action="store_true", help="Skriv till Odoo")
    p.add_argument("--tvinga", action="store_true",
                   help="Tillåt många avslut och fastigheter utanför röstlängden")
    args = p.parse_args(argv)

    owners = read_owners(args.xlsx)
    print(f"{len(owners)} ägare, {sum(not innehav(r) for r in owners.values())} utan innehav\n")

    if args.jamfor:
        wanted = wanted_holdings(owners)
        current = wanted_holdings(read_owners(args.jamfor))
        print_plan(owners, wanted, current, *plan(wanted, current))
        return

    if not args.db:
        sys.exit("Ange --db (databasen för GSF).")
    m = re.search(r"\d{4}-\d{2}-\d{2}", Path(args.xlsx).name)
    export_date = args.datum or (m.group(0) if m else None)
    if not export_date:
        sys.exit("Hittar inget datum i filnamnet, ange --datum.")
    dt.date.fromisoformat(export_date)

    if args.rostlangd:
        d = re.search(r"\d{4}[-_]\d{2}[-_]\d{2}", Path(args.rostlangd).name)
        if d and d.group(0).replace("_", "-") != export_date:
            print(f"  VARNING röstlängden är från {d.group(0)}, ägarförteckningen från {export_date}")

    from clio_odoo import connect
    sync(connect(url=args.url, db=args.db), owners, export_date, args.skriv, args.tvinga,
         args.rostlangd)


if __name__ == "__main__":
    main()
