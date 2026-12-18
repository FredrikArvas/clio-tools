"""
build_agarhistorik.py - Bygger ägarperioder per fastighet ur arkiverade medlemsregister.

Steg 1 (denna fil, endast läsning): läser alla xlsx-ögonblicksbilder, normaliserar namn,
bygger perioder (förvärv/försäljning som intervall mellan två listor) och skriver
en granskningsfil (CSV, UTF-8 med BOM, öppnas i Excel). Rör inte Odoo.

Körning:
    python build_agarhistorik.py <mapp med medlemsregister> <utfil.csv>

Stdlib endast. Binära .xls (2014/2017) hoppas över tills de konverterats till xlsx.
"""

from __future__ import annotations

import csv
import difflib
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")
SKIP = ("Analys", "_FA.", "Vägfas-vs", "exempeldata")


def _col(ref: str) -> int:
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group():
        n = n * 26 + ord(ch) - 64
    return n - 1


def read_sheet(path: Path) -> list[dict[int, str]]:
    z = zipfile.ZipFile(path)
    ss = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", NS):
            ss.append("".join(t.text or "" for t in si.iter(f"{{{NS['m']}}}t")))
    x = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
    rows = []
    for r in x.findall(".//m:row", NS):
        d = {}
        for c in r.findall("m:c", NS):
            v = c.find("m:v", NS)
            if v is not None:
                d[_col(c.get("r"))] = ss[int(v.text)] if c.get("t") == "s" else v.text
        rows.append(d)
    return rows


def norm_name(first: str, last: str) -> str:
    s = f"{first} {last}".lower()
    s = re.sub(r"c/o\s+\S+|dödsbo|\bdb\b", " ", s)
    s = re.sub(r"[^a-zåäöéü ]", " ", s)
    return " ".join(s.split())


def same_person(a: str, b: str) -> bool:
    return a == b or difflib.SequenceMatcher(None, a, b).ratio() >= 0.88


def load_snapshots(folder: Path):
    snaps = []
    for f in sorted(folder.glob("*Medlemsregister_20*.xlsx")):
        if any(s in f.name for s in SKIP):
            continue
        m = DATE_RE.search(f.name)
        if not m:
            continue
        rows = read_sheet(f)
        inv = {v: k for k, v in rows[0].items()}
        kf, fn, en = inv.get("Fastighet"), inv.get("Förnamn"), inv.get("Efternamn")
        if None in (kf, fn, en):
            continue
        owners: dict[str, list[tuple[str, str]]] = {}
        for r in rows[1:]:
            prop = r.get(kf, "").strip()
            if prop in ("", "0"):
                continue
            first, last = r.get(fn, ""), r.get(en, "")
            owners.setdefault(prop, []).append((norm_name(first, last), f"{first} {last}".strip()))
        snaps.append((m.group(1), f.name, owners))
    snaps.sort(key=lambda s: s[0])
    return snaps


def build_periods(snaps):
    """Returnerar lista av dict: fastighet, namn, from_earliest, first_seen, last_seen, to_latest."""
    props = sorted({p for _, _, o in snaps for p in o})
    out = []
    for prop in props:
        open_periods: list[dict] = []
        closed: list[dict] = []
        prev_date = None
        for date, fname, owners in snaps:
            present = owners.get(prop)
            if present is None:  # fastigheten saknas i listan, ingen slutsats
                continue
            matched = set()
            for key, shown in present:
                hit = next((p for p in open_periods if same_person(p["key"], key)), None)
                if hit:
                    hit["last_seen"] = date
                    matched.add(id(hit))
                else:
                    open_periods.append({
                        "fastighet": prop, "key": key, "namn": shown,
                        "from_earliest": prev_date, "first_seen": date,
                        "last_seen": date, "to_latest": None, "src": fname,
                    })
                    matched.add(id(open_periods[-1]))
            for p in [p for p in open_periods if id(p) not in matched]:
                p["to_latest"] = date
                closed.append(p)
                open_periods.remove(p)
            prev_date = date
        out.extend(closed + open_periods)
    return out


def main(folder: str, outfile: str) -> None:
    snaps = load_snapshots(Path(folder))
    print(f"{len(snaps)} ögonblicksbilder: {snaps[0][0]} .. {snaps[-1][0]}")
    periods = build_periods(snaps)
    per_prop: dict[str, int] = {}
    for p in periods:
        per_prop[p["fastighet"]] = per_prop.get(p["fastighet"], 0) + 1
    with open(outfile, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(["Fastighet", "Namn", "Förvärv tidigast", "Sågs först", "Sågs sist",
                    "Försäljning senast", "Status", "Andel (antagen)", "Källa"])
        for p in sorted(periods, key=lambda x: (x["fastighet"], x["first_seen"])):
            status = "tidigare" if p["to_latest"] else "nuvarande"
            n_open = sum(1 for q in periods if q["fastighet"] == p["fastighet"] and not q["to_latest"])
            share = "" if p["to_latest"] else round(100 / max(n_open, 1), 2)
            w.writerow([p["fastighet"], p["namn"], p["from_earliest"] or "", p["first_seen"],
                        p["last_seen"], p["to_latest"] or "", status, share, p["src"]])
    former = sum(1 for p in periods if p["to_latest"])
    print(f"{len(periods)} perioder, varav {former} tidigare ägare. Skrev {outfile}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
