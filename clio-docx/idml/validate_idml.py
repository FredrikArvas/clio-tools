"""
validate_idml.py
Strukturkontroll av ett IDML-paket utan InDesign. Bara standardbiblioteket.

Usage:
    python clio-docx/idml/validate_idml.py rapport.idml [--quiet]

Kontrollerar:
    - zip: `mimetype` är första posten, okomprimerad, utan extrafält, med rätt innehåll
    - all XML är välformad
    - designmap.xml: alla idPkg-referenser finns i paketet, StoryList stämmer med berättelserna
    - META-INF/container.xml pekar på designmap.xml
    - textramar: ParentStory finns, kedjan Previous/Next är konsekvent
    - alla AppliedParagraphStyle/AppliedCharacterStyle/AppliedCellStyle/AppliedTableStyle/
      NextStyle/BasedOn som används är definierade i Styles.xml
    - alla färgreferenser (FillColor, *StrokeColor, RuleBelowColor) finns i Graphic.xml
    - tabeller: antal Row, Column och Cell stämmer med HeaderRowCount + BodyRowCount och
      ColumnCount, och cellnamnen täcker rutnätet
    - sidor: AppliedMaster finns, Section.PageStart finns, PagesPerDocument = antal sidor

Avslutar med kod 1 om något fel hittas.
"""

from __future__ import annotations

import re
import struct
import sys
import zipfile
import xml.etree.ElementTree as ET

__version__ = "1.0.0"

MIMETYPE = "application/vnd.adobe.indesign-idml-package"
PKG_NS = "http://ns.adobe.com/AdobeInDesign/idml/1.0/packaging"
BUILTIN_PREFIX = ("$ID/",)
COLOR_ATTRS = ("FillColor", "StrokeColor", "RuleBelowColor", "RuleAboveColor",
               "TopEdgeStrokeColor", "BottomEdgeStrokeColor", "LeftEdgeStrokeColor",
               "RightEdgeStrokeColor", "TopBorderStrokeColor", "BottomBorderStrokeColor",
               "LeftBorderStrokeColor", "RightBorderStrokeColor")


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def check(path: str) -> tuple[list[str], dict]:
    errors: list[str] = []
    info: dict = {}

    # ── zip och mimetype ──
    with open(path, "rb") as fh:
        head = fh.read(30 + 8)
    if head[:4] != b"PK\x03\x04":
        return [f"{path}: inte en zip-fil"], info
    method, = struct.unpack("<H", head[8:10])
    name_len, extra_len = struct.unpack("<HH", head[26:30])
    with open(path, "rb") as fh:
        fh.seek(30)
        first_name = fh.read(name_len).decode("utf-8", "replace")
    if first_name != "mimetype":
        errors.append(f"första posten är {first_name!r}, inte 'mimetype'")
    if method != 0:
        errors.append("mimetype är komprimerad (ska vara lagrad, metod 0)")
    if extra_len:
        errors.append("mimetype har extrafält i lokala huvudet")

    zf = zipfile.ZipFile(path)
    bad = zf.testzip()
    if bad:
        errors.append(f"CRC-fel i {bad}")
    names = zf.namelist()
    info["files"] = len(names)
    if zf.read("mimetype").decode("ascii", "replace") != MIMETYPE:
        errors.append("mimetype har fel innehåll")

    trees: dict[str, ET.Element] = {}
    for n in names:
        if n.endswith(".xml"):
            try:
                trees[n] = ET.fromstring(zf.read(n))
            except ET.ParseError as exc:
                errors.append(f"{n}: inte välformad XML ({exc})")
    if errors and any("välformad" in e for e in errors):
        return errors, info

    # ── container och designmap ──
    cont = trees.get("META-INF/container.xml")
    if cont is None or not any(e.get("full-path") == "designmap.xml" for e in cont.iter() if local(e.tag) == "rootfile"):
        errors.append("META-INF/container.xml saknas eller pekar inte på designmap.xml")
    dm = trees.get("designmap.xml")
    if dm is None:
        return errors + ["designmap.xml saknas"], info
    if b"<?aid " not in zf.read("designmap.xml"):
        errors.append("designmap.xml saknar <?aid ...?>-instruktionen")
    refs = [e.get("src") for e in dm if e.tag.startswith("{" + PKG_NS + "}")]
    for src in refs:
        if src not in names:
            errors.append(f"designmap refererar till {src}, som saknas i paketet")
    for n in names:
        if n.endswith(".xml") and n not in refs and n not in ("designmap.xml", "META-INF/container.xml"):
            errors.append(f"{n} finns i paketet men refereras inte från designmap.xml")

    story_files = {n: t for n, t in trees.items() if n.startswith("Stories/")}
    story_ids = set()
    for n, t in story_files.items():
        for e in t:
            if local(e.tag) == "Story":
                story_ids.add(e.get("Self"))
    story_list = set((dm.get("StoryList") or "").split())
    if story_list != story_ids:
        errors.append(f"StoryList {sorted(story_list)} stämmer inte med berättelserna {sorted(story_ids)}")
    info["stories"] = len(story_ids)

    # ── definitioner ──
    styles = trees.get("Resources/Styles.xml")
    graphic = trees.get("Resources/Graphic.xml")
    defined = set()
    for t in (styles, graphic):
        if t is not None:
            defined |= {e.get("Self") for e in t.iter() if e.get("Self")}
    style_names = {e.get("Name") for e in styles.iter() if e.get("Name")} if styles is not None else set()
    info["paragraph_styles"] = sum(1 for e in styles.iter() if local(e.tag) == "ParagraphStyle") if styles is not None else 0
    info["character_styles"] = sum(1 for e in styles.iter() if local(e.tag) == "CharacterStyle") if styles is not None else 0

    def need(ref: str | None, where: str, kind: str) -> None:
        if not ref or ref in ("n",) or ref in defined:
            return
        errors.append(f"{where}: {kind} {ref!r} är inte definierad")

    for n, t in trees.items():
        for e in t.iter():
            tag = local(e.tag)
            for attr, kind in (("AppliedParagraphStyle", "styckeformat"), ("AppliedCharacterStyle", "teckenformat"),
                               ("AppliedCellStyle", "cellformat"), ("AppliedTableStyle", "tabellformat"),
                               ("NextStyle", "styckeformat"), ("HeaderRegionCellStyle", "cellformat"),
                               ("BodyRegionCellStyle", "cellformat"), ("AppliedObjectStyle", "objektformat")):
                need(e.get(attr), f"{n} <{tag}>", kind)
            for attr in COLOR_ATTRS:
                need(e.get(attr), f"{n} <{tag}>", "färg")
            if tag == "BasedOn" and e.text and e.get("type") == "object":
                need(e.text.strip(), f"{n} BasedOn", "format")
            if tag == "BasedOn" and e.text and e.get("type") == "string":
                if e.text.strip() not in style_names:
                    errors.append(f"{n}: BasedOn {e.text.strip()!r} är inte ett formatnamn")

    # ── sidor, ramar, mallar ──
    frames, pages = {}, []
    masters = set()
    for n, t in trees.items():
        if n.startswith("MasterSpreads/"):
            masters |= {e.get("Self") for e in t.iter() if local(e.tag) == "MasterSpread"}
    for n, t in trees.items():
        if not (n.startswith("Spreads/") or n.startswith("MasterSpreads/")):
            continue
        for e in t.iter():
            tag = local(e.tag)
            if tag == "TextFrame":
                frames[e.get("Self")] = e
                if e.get("ParentStory") not in story_ids:
                    errors.append(f"{n}: textram {e.get('Self')} har okänd ParentStory {e.get('ParentStory')}")
                pts = [p for p in e.iter() if local(p.tag) == "PathPointType"]
                if len(pts) != 4:
                    errors.append(f"{n}: textram {e.get('Self')} har {len(pts)} hörnpunkter, väntat 4")
            if tag == "Page" and n.startswith("Spreads/"):
                pages.append(e.get("Self"))
                am = e.get("AppliedMaster")
                if am != "n" and am not in masters:
                    errors.append(f"{n}: sida {e.get('Self')} har okänd mallsida {am}")
    for fid, f in frames.items():
        nxt, prv = f.get("NextTextFrame"), f.get("PreviousTextFrame")
        if nxt != "n":
            if nxt not in frames:
                errors.append(f"textram {fid}: NextTextFrame {nxt} finns inte")
            elif frames[nxt].get("PreviousTextFrame") != fid:
                errors.append(f"textram {fid} → {nxt}: länken är inte ömsesidig")
            elif frames[nxt].get("ParentStory") != f.get("ParentStory"):
                errors.append(f"textram {fid} → {nxt}: olika berättelser")
        if prv != "n" and prv not in frames:
            errors.append(f"textram {fid}: PreviousTextFrame {prv} finns inte")
    for sid in story_ids:
        heads = [fid for fid, f in frames.items() if f.get("ParentStory") == sid and f.get("PreviousTextFrame") == "n"]
        if len(heads) != 1:
            errors.append(f"berättelse {sid} har {len(heads)} första ramar, väntat 1")
    info["pages"] = len(pages)
    info["text_frames"] = len(frames)
    for e in dm:
        if local(e.tag) == "Section" and e.get("PageStart") not in pages:
            errors.append(f"Section.PageStart {e.get('PageStart')} finns inte")
    prefs = trees.get("Resources/Preferences.xml")
    if prefs is not None:
        for e in prefs.iter():
            if local(e.tag) == "DocumentPreference" and e.get("PagesPerDocument") and int(e.get("PagesPerDocument")) != len(pages):
                errors.append(f"PagesPerDocument {e.get('PagesPerDocument')} ≠ {len(pages)} sidor")

    # ── tabeller ──
    tables = 0
    for n, t in story_files.items():
        for tbl in t.iter():
            if local(tbl.tag) != "Table":
                continue
            tables += 1
            rows = int(tbl.get("HeaderRowCount", 0)) + int(tbl.get("BodyRowCount", 0)) + int(tbl.get("FooterRowCount", 0))
            cols = int(tbl.get("ColumnCount", 0))
            r = [c for c in tbl if local(c.tag) == "Row"]
            c = [c for c in tbl if local(c.tag) == "Column"]
            cells = [c for c in tbl if local(c.tag) == "Cell"]
            if len(r) != rows or len(c) != cols:
                errors.append(f"{n} tabell {tbl.get('Self')}: {len(r)} rader/{len(c)} kolumner, väntat {rows}/{cols}")
            want = {f"{ci}:{ri}" for ri in range(rows) for ci in range(cols)}
            got = {x.get("Name") for x in cells}
            if want != got:
                errors.append(f"{n} tabell {tbl.get('Self')}: cellnamnen täcker inte rutnätet ({len(got)} av {len(want)})")
    info["tables"] = tables

    # ── Self-id ska vara unika ──
    seen: dict[str, str] = {}
    for n, t in trees.items():
        for e in t.iter():
            s = e.get("Self")
            if s and local(e.tag) not in ("Properties",):
                if s in seen and seen[s] != n:
                    errors.append(f"Self {s!r} förekommer i både {seen[s]} och {n}")
                seen.setdefault(s, n)
    return errors, info


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    path = argv[0]
    errors, info = check(path)
    if "--quiet" not in argv:
        print(f"{path}: " + ", ".join(f"{k}={v}" for k, v in info.items()))
    for e in errors:
        print("FEL:", e)
    print("OK" if not errors else f"{len(errors)} fel")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
