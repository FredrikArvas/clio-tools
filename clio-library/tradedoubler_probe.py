"""
tradedoubler_probe.py — Finns det bokdata att hämta via Tradedoubler?

Listar produktflödena som nyckeln ger tillgång till, pekar ut Bokus och
Adlibris och provar några ISBN mot dem. Skriver inget till disk.

Nyckeln (systemet PRODUCTS) läses ur TRADEDOUBLER_PRODUCTS_TOKEN i miljön
eller i clio-tools/.env.

Kör:
    python clio-library/tradedoubler_probe.py
    python clio-library/tradedoubler_probe.py --isbn 9789100192655
    python clio-library/tradedoubler_probe.py --csv <fil.csv> --antal 20
"""

import argparse
import csv
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API_ROOT = "https://api.tradedoubler.com/1.0"
TOKEN_VARIABLE = "TRADEDOUBLER_PRODUCTS_TOKEN"
ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
BOOKSHOP_PROGRAMS = {"362": "Bokus", "21": "Adlibris"}
TIMEOUT_SECONDS = 30
DEFAULT_SAMPLE_SIZE = 10

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_NO_BOOKSHOP_FEED = 2


class ProbeError(Exception):
    """Fel som ska visas för användaren. Innehåller aldrig nyckeln."""


def read_token(env_file=ENV_FILE):
    token = os.environ.get(TOKEN_VARIABLE, "").strip()
    if not token and env_file.exists():
        for line in env_file.read_text(encoding="utf-8-sig").splitlines():
            name, separator, value = line.partition("=")
            if separator and name.strip() == TOKEN_VARIABLE:
                token = value.strip().strip("\"'")
    if not token:
        raise ProbeError(f"{TOKEN_VARIABLE} saknas. Lägg den i {env_file}.")
    return token


def build_url(service, token, **matrix):
    """Tradedoublers matrissyntax: .../products.json;fid=1;isbn=2?token=..."""
    keys = "".join(f";{key}={urllib.parse.quote(str(value))}"
                   for key, value in matrix.items())
    return f"{API_ROOT}/{service}.json{keys}?token={urllib.parse.quote(token)}"


def fetch_json(service, token, **matrix):
    try:
        url = build_url(service, token, **matrix)
        with urllib.request.urlopen(url, timeout=TIMEOUT_SECONDS) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", "replace")[:300]
        detail = detail.replace(token, "***")
        raise ProbeError(f"{service}: HTTP {error.code} {detail}") from None
    except urllib.error.URLError as error:
        raise ProbeError(f"{service}: kunde inte nå API:et ({error.reason})") from None
    except (TimeoutError, ValueError) as error:
        raise ProbeError(f"{service}: oläsligt svar ({type(error).__name__})") from None


def bookshop_name(feed):
    """'Bokus', 'Adlibris' eller None, utifrån flödets program och namn."""
    programs = feed.get("programs") or []
    for program in programs:
        shop = BOOKSHOP_PROGRAMS.get(str(program.get("programId")))
        if shop:
            return shop
    names = [feed.get("name")] + [program.get("name") for program in programs]
    text = " ".join(str(name) for name in names if name).lower()
    return next((shop for shop in BOOKSHOP_PROGRAMS.values()
                 if shop.lower() in text), None)


def clean_isbn(raw):
    """ISBN-10 eller ISBN-13 utan skiljetecken, annars None."""
    value = re.sub(r"[^0-9X]", "", str(raw or "").upper())
    return value if len(value) in (10, 13) else None


def read_isbns(csv_path, sample_size):
    """Jämnt spritt urval ur en CSV med kolumnen isbn13 eller isbn."""
    with open(csv_path, newline="", encoding="utf-8-sig") as handle:
        header = handle.readline()
        handle.seek(0)
        delimiter = ";" if ";" in header else ","
        rows = list(csv.DictReader(handle, delimiter=delimiter))
    found = []
    for row in rows:
        columns = {str(key).lower(): value for key, value in row.items()}
        isbn = clean_isbn(columns.get("isbn13")) or clean_isbn(columns.get("isbn"))
        if isbn and isbn not in found:
            found.append(isbn)
    if len(found) <= sample_size:
        return found
    return [found[index * len(found) // sample_size] for index in range(sample_size)]


def summarize_product(product):
    offers = product.get("offers") or [{}]
    return {
        "title": product.get("name") or "(utan titel)",
        "has_image": bool((product.get("productImage") or {}).get("url")),
        "description_length": len(product.get("description") or ""),
        "has_link": bool(offers[0].get("productUrl")),
    }


def search_isbn(token, feed_id, isbn):
    """Butiken väljer själv om ISBN ligger i fältet isbn eller ean."""
    for key in ("isbn", "ean"):
        answer = fetch_json("products", token, fid=feed_id, **{key: isbn})
        products = answer.get("products") or []
        if products:
            return summarize_product(products[0])
    return None


def print_feeds(feeds):
    print(f"Flöden som nyckeln ger tillgång till: {len(feeds)}")
    for feed in feeds:
        marker = "*" if bookshop_name(feed) else " "
        print(f" {marker} {feed.get('feedId')}: {feed.get('name')} "
              f"({feed.get('numberOfProducts')} produkter)")


def probe_feed(token, feed, isbns):
    print(f"\n{bookshop_name(feed)}, flöde {feed.get('feedId')}")
    hits = []
    for isbn in isbns:
        result = search_isbn(token, feed.get("feedId"), isbn)
        if not result:
            print(f"  {isbn}: ingen träff")
            continue
        hits.append(result)
        print(f"  {isbn}: {result['title']} | omslag {'ja' if result['has_image'] else 'nej'}"
              f" | text {result['description_length']} tecken"
              f" | länk {'ja' if result['has_link'] else 'nej'}")
    images = sum(hit["has_image"] for hit in hits)
    texts = sum(hit["description_length"] > 0 for hit in hits)
    print(f"  Träffar {len(hits)}/{len(isbns)}, omslag {images}, text {texts}")


def parse_arguments(argv):
    parser = argparse.ArgumentParser(description="Prova Tradedoublers produktflöden")
    parser.add_argument("--isbn", action="append", default=[], help="kan anges flera gånger")
    parser.add_argument("--csv", help="CSV med kolumnen isbn13 eller isbn")
    parser.add_argument("--antal", type=int, default=DEFAULT_SAMPLE_SIZE,
                        help="antal ISBN ur CSV-filen")
    return parser.parse_args(argv)


def run(arguments):
    token = read_token()
    isbns = [isbn for isbn in map(clean_isbn, arguments.isbn) if isbn]
    if arguments.csv:
        isbns += read_isbns(arguments.csv, max(arguments.antal, 1))
    feeds = fetch_json("productFeeds", token).get("feeds") or []
    print_feeds(feeds)
    shop_feeds = [feed for feed in feeds if bookshop_name(feed)]
    if not shop_feeds:
        print("\nInget flöde från Bokus eller Adlibris.")
        return EXIT_NO_BOOKSHOP_FEED
    if not isbns:
        print("\nAnge --isbn eller --csv för att prova sökningen.")
        return EXIT_OK
    for feed in shop_feeds:
        probe_feed(token, feed, isbns)
    return EXIT_OK


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        return run(parse_arguments(argv))
    except (ProbeError, OSError) as error:
        print(f"FEL: {error}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
