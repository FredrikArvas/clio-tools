"""
digikam_search.py — Sök i DigiKam-databas efter bilder

Söker i: taggar, kommentarer, bildnamn, albumnamn, bildtitel (IPTC/XMP)

Usage:
    python digikam_search.py "bro"
    python digikam_search.py "bridge" --db "D:/Pictures/digikam4.db"
    python digikam_search.py "bro" --limit 50 --open
"""

import sys
import io
import argparse
import sqlite3
import subprocess
from pathlib import Path

if hasattr(sys.stdout, "buffer"):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from digikam_db import find_db, _resolve_path

GRN = "\033[92m"
YEL = "\033[93m"
GRY = "\033[90m"
BLD = "\033[1m"
NRM = "\033[0m"
CYN = "\033[96m"


def search(conn: sqlite3.Connection, term: str, limit: int = 30) -> list[dict]:
    pat = f"%{term}%"

    rows = conn.execute("""
        SELECT DISTINCT
            i.id,
            ar.specificPath,
            al.relativePath,
            i.name,
            GROUP_CONCAT(DISTINCT t.name) AS tags,
            ic.comment,
            ip.title
        FROM Images i
        JOIN Albums al ON al.id = i.album
        JOIN AlbumRoots ar ON ar.id = al.albumRoot
        LEFT JOIN ImageTags it ON it.imageid = i.id
        LEFT JOIN Tags t ON t.id = it.tagid
        LEFT JOIN ImageComments ic ON ic.imageid = i.id
        LEFT JOIN ImageProperties ip ON ip.imageid = i.id AND ip.property = 'title'
        WHERE
            t.name LIKE ?
            OR ic.comment LIKE ?
            OR i.name LIKE ?
            OR al.relativePath LIKE ?
            OR ip.title LIKE ?
        GROUP BY i.id
        ORDER BY al.relativePath, i.name
        LIMIT ?
    """, (pat, pat, pat, pat, pat, limit)).fetchall()

    results = []
    for row in rows:
        img_id, specific_path, rel_album, filename, tags, comment, title = row
        abs_path = _resolve_path(specific_path, rel_album) if specific_path else rel_album
        full_path = str(Path(abs_path) / filename) if abs_path else filename
        results.append({
            "id": img_id,
            "path": full_path,
            "album": rel_album,
            "filename": filename,
            "tags": tags or "",
            "comment": (comment or "").replace("\n", " ")[:100],
            "title": title or "",
        })
    return results


def print_results(results: list[dict], term: str):
    print(f"\n{BLD}Sökning: '{term}' — {len(results)} träff(ar){NRM}\n")
    for r in results:
        print(f"  {GRN}{r['filename']}{NRM}")
        print(f"  {GRY}{r['path']}{NRM}")
        if r["tags"]:
            print(f"  Taggar:    {CYN}{r['tags']}{NRM}")
        if r["title"]:
            print(f"  Titel:     {r['title']}")
        if r["comment"]:
            print(f"  Kommentar: {r['comment']}")
        print()


def open_in_explorer(path: str):
    p = Path(path)
    if p.exists():
        subprocess.run(["explorer", "/select,", str(p)])
    else:
        print(f"{YEL}Filen finns inte lokalt: {path}{NRM}")


def main():
    parser = argparse.ArgumentParser(description="Sök i DigiKam-databas")
    parser.add_argument("query", help="Sökterm (t.ex. 'bro' eller 'bridge')")
    parser.add_argument("--db", help="Sökväg till digikam4.db (hittas automatiskt om utelämnad)")
    parser.add_argument("--limit", type=int, default=30, help="Max antal träffar (default 30)")
    parser.add_argument("--open", action="store_true", help="Öppna första träffen i Explorer")
    args = parser.parse_args()

    db_path = Path(args.db) if args.db else find_db()
    if not db_path or not db_path.exists():
        print(f"{YEL}DigiKam-databas hittades inte.{NRM}")
        print("Ange sökväg med --db, t.ex.:")
        print('  python digikam_search.py "bro" --db "D:\\Pictures\\digikam4.db"')
        sys.exit(1)

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        results = search(conn, args.query, args.limit)
        print_results(results, args.query)

        if args.open and results:
            open_in_explorer(results[0]["path"])
        elif results and not args.open:
            print(f"  Tips: lägg till {YEL}--open{NRM} för att öppna första träffen i Explorer")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
