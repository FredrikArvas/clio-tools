"""Tester för sync_vagfas.py mot en låtsas-Odoo. Påhittade uppgifter."""

import sys
from pathlib import Path

import openpyxl
import pytest

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent.parent))
import sync_vagfas as sv


class Model:
    def __init__(self, rows=()):
        self.rows = {}
        for r in rows:
            self.create(dict(r))

    def create(self, vals):
        rid = len(self.rows) + 1
        row = {"id": rid}
        if "property_ids" in vals:  # gsf.medlem
            row["active"] = True
        self.rows[rid] = row
        self.write([rid], vals)
        return rid

    def write(self, ids, vals):
        for i in ids:
            for k, v in vals.items():
                # Many2many skrivs som [(6, 0, ids)] och läses som id-lista.
                if k in ("property_ids", "partner_ids"):
                    v = list(v[0][2])
                self.rows[i][k] = v

    def search_read(self, domain, fields):
        def match(row):
            for field, op, value in domain:
                if op == "=like":
                    if not str(row.get(field, "")).startswith(value.rstrip("%")):
                        return False
                elif (row.get(field) or False) != value:
                    return False
            return True
        return [dict(r) for r in self.rows.values() if match(r)]


class Env(dict):
    def __missing__(self, name):
        self[name] = Model()
        return self[name]


def agarforteckning(*rader):
    """rader: (id, förnamn, fastigheter)"""
    return {f"gsf-{i}": {"Unikt ID": i, "Förnamn": n, "Efternamn": "Test", "Namn": f"{n} Test",
                         "Typ": "Fysisk person", "Fastigheter": "\n".join(f),
                         "Ägarandel": "\n".join("50%" for _ in f)}
            for i, n, f in rader}


def rostlangd(tmp_path, andelstal, medlemmar, summa=None):
    wb = openpyxl.Workbook()
    om = wb.active
    om.title = "Omröstning"
    om.append(["Ägare", "Fastighet"])
    for m in medlemmar:
        om.append(["x", ", ".join(m)])
    om.append([str(len(medlemmar)), len(medlemmar)])
    om.append(["Datum: 2027-01-01", ""])
    rl = wb.create_sheet("Röstlängd")
    rl.append(["Fastighet", "Sammanräknad röst", sv.ANDELSTAL_KOLUMN])
    for code, v in andelstal.items():
        rl.append([code, 0.1, v])
    rl.append(["Summa", 1, sum(andelstal.values()) if summa is None else summa])
    path = tmp_path / "2027-01-01_andelstal.xlsx"
    wb.save(path)
    return str(path)


AGARE = agarforteckning((1, "Anna", ["X 1:1", "X 1:2"]), (2, "Bo", ["X 1:3"]), (3, "Cia", ["X 1:3"]))
ANDELSTAL = {"X 1:1": 1, "X 1:2": 0.2, "X 1:3": 1}
MEDLEMMAR = [("X 1:1", "X 1:2"), ("X 1:3",)]


def kor(env, tmp_path, owners=AGARE, andelstal=ANDELSTAL, medlemmar=MEDLEMMAR, date="2027-01-01", **kw):
    sv.sync(env, owners, date, kw.pop("write", True),
            rostlangd=rostlangd(tmp_path, andelstal, medlemmar), **kw)


def aktiva(env):
    return env["gsf.medlem"].search_read([("active", "=", True)], [])


def test_summa_och_sidfot_blir_inte_medlemmar(tmp_path):
    andelstal, medlemmar = sv.read_rostlangd(rostlangd(tmp_path, ANDELSTAL, MEDLEMMAR))
    assert andelstal == ANDELSTAL
    assert medlemmar == MEDLEMMAR


def test_fel_totalrad_avbryter(tmp_path):
    with pytest.raises(SystemExit, match="totalrad"):
        sv.read_rostlangd(rostlangd(tmp_path, ANDELSTAL, MEDLEMMAR, summa=99))


def test_totalrad_utan_sparat_varde(tmp_path):
    andelstal, _ = sv.read_rostlangd(rostlangd(tmp_path, ANDELSTAL, MEDLEMMAR, summa="=SUM(C2:C4)"))
    assert andelstal == ANDELSTAL


def test_okand_rad_fore_totalraden_avbryter(tmp_path):
    with pytest.raises(SystemExit, match="Okänd rad"):
        sv.read_rostlangd(rostlangd(tmp_path, {**ANDELSTAL, "X S:1": 1}, MEDLEMMAR))


def test_skriver_andelstal_och_medlemmar(tmp_path):
    env = Env()
    kor(env, tmp_path)
    props = {p["code"]: p["gsf_andelstal"] for p in env["property.property"].rows.values()}
    assert props == ANDELSTAL
    medlemmar = aktiva(env)
    assert sorted((len(m["property_ids"]), len(m["partner_ids"])) for m in medlemmar) == [(1, 2), (2, 1)]


def test_andra_korningen_andrar_inget(tmp_path):
    env = Env()
    kor(env, tmp_path)
    fore = {k: dict(v) for k, v in env["gsf.medlem"].rows.items()}
    kor(env, tmp_path)
    assert env["gsf.medlem"].rows == fore


def test_agarbyte_avslutar_och_skapar(tmp_path):
    env = Env()
    agare = agarforteckning(*[(i, f"P{i}", [f"X 2:{i}"]) for i in range(1, 11)])
    andelstal = {f"X 2:{i}": 1 for i in range(1, 11)}
    medlemmar = [(c,) for c in andelstal]
    kor(env, tmp_path, agare, andelstal, medlemmar)
    nya = agarforteckning(*[(i if i != 1 else 99, f"P{i}", [f"X 2:{i}"]) for i in range(1, 11)])
    kor(env, tmp_path, nya, andelstal, medlemmar, date="2027-05-01")
    assert len(aktiva(env)) == 10
    avslutade = [m for m in env["gsf.medlem"].rows.values() if not m["active"]]
    assert [m["date_to"] for m in avslutade] == ["2027-05-01"]


def test_torrkorning_skriver_inget(tmp_path):
    env = Env()
    kor(env, tmp_path, write=False)
    assert not env["gsf.medlem"].rows and not env["property.property"].rows
    assert not env["res.partner"].rows


def test_fastighet_utanfor_rostlangden_stoppar_innan_nagot_skrivs(tmp_path):
    env = Env()
    utan = {"X 1:1": 1, "X 1:2": 0.2}
    with pytest.raises(SystemExit, match="AVBRUTET"):
        kor(env, tmp_path, andelstal=utan, medlemmar=[("X 1:1", "X 1:2")])
    assert not env["res.partner"].rows
    kor(env, tmp_path, andelstal=utan, medlemmar=[("X 1:1", "X 1:2")], force=True)
    assert len(aktiva(env)) == 1


def test_fullmaktsrad_blir_inte_agare(tmp_path):
    wb = openpyxl.Workbook()
    wb.active.append(["Unikt ID", "Förnamn", "Efternamn", "Fastigheter", "Ägarandel", "Gatuadress"])
    wb.active.append([1, "Anna", "Test", "X 1:1", "100%", "Testvägen 1"])
    wb.active.append([2, "Bo", "Test", "X 1:1", "0%", "Stående fullmakt för Anna"])
    wb.active.append([3, "Cia", "Test", "X 1:1", "0%", "Testvägen 3"])
    wb.save(tmp_path / "agare.xlsx")
    # Bara noteringen hoppas över; anhöriga utan notering är kvar.
    assert set(sv.read_owners(str(tmp_path / "agare.xlsx"))) == {"gsf-1", "gsf-3"}


def med_anhorig(andel="0%"):
    owners = agarforteckning((1, "Anna", ["X 1:1", "X 1:2"]), (2, "Bo", ["X 1:3"]),
                             (3, "Cia", ["X 1:3"]), (4, "Dan", ["X 1:1"]))
    owners["gsf-4"]["Ägarandel"] = andel
    return owners


def status(env, ref):
    pid = env["res.partner"].search_read([("ref", "=", ref)], [])[0]["id"]
    return [(s["partner_status"], s.get("date_to") or False)
            for s in env["property.stakeholder"].search_read([("partner_id", "=", pid)], [])]


def test_anhorig_blir_slakt_och_inte_medlemsagare(tmp_path):
    env = Env()
    kor(env, tmp_path, med_anhorig())
    assert status(env, "gsf-4") == [("slakt", False)]
    assert sorted(len(m["partner_ids"]) for m in aktiva(env)) == [1, 2]
    fore = {k: dict(v) for k, v in env["property.stakeholder"].rows.items()}
    kor(env, tmp_path, med_anhorig())
    assert env["property.stakeholder"].rows == fore


def test_agare_som_blir_noll_gors_om_utan_forsaljning(tmp_path):
    env = Env()
    kor(env, tmp_path, med_anhorig("50%"))
    assert status(env, "gsf-4") == [("legal_owner", False)]
    # Så få medlemmar att skyddet mot många avslut slår till: tvinga.
    kor(env, tmp_path, med_anhorig(), date="2027-05-01", force=True)
    assert status(env, "gsf-4") == [("slakt", False)]


def test_anhorig_som_forsvinner_avslutas(tmp_path):
    env = Env()
    kor(env, tmp_path, med_anhorig())
    owners = med_anhorig()
    owners["gsf-4"]["Fastigheter"] = ""
    kor(env, tmp_path, owners, date="2027-05-01")
    assert status(env, "gsf-4") == [("slakt", "2027-05-01")]


def test_fastighet_utan_agare_avbryter(tmp_path):
    with pytest.raises(SystemExit, match="utan ägare"):
        kor(Env(), tmp_path, andelstal={**ANDELSTAL, "X 9:9": 1}, medlemmar=MEDLEMMAR + [("X 9:9",)])
