"""goodreads_fetch.py — hämta användares Goodreads-bokhyllor till CSV via Playwright.

Goodreads stängde sitt öppna API 2020 och CSV-exporten finns bara för det
egna kontot. För andra användare (familj/vänner) läses därför deras
"Mina böcker"-lista (/review/list/<id>) i en inloggad webbläsarsession.
Sessionen sparas i en persistent profil, så inloggning görs bara en gång.

Raderna på någon annans lista visar inte vilken hylla boken står på. Med
``--shelf all`` hämtas därför en hylla i taget: kolumnen ``status`` får
Goodreads exklusiva hylla (read, to-read, currently-reading …) och ``hyllor``
får status plus profilens egna taggar.

Användning (se även README-sektionen "Goodreads-hämtning"):
    python goodreads_fetch.py --login              # engång: logga in manuellt
    python goodreads_fetch.py                      # alla profiler, shelf "read"
    python goodreads_fetch.py --only <nyckel> --shelf all
    python goodreads_fetch.py --debug              # spara HTML vid 0 träffar
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from playwright.sync_api import Page, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeout

logger = logging.getLogger("goodreads_fetch")

BASE_URL = "https://www.goodreads.com"
PROFILE_DIR = Path.home() / ".clio" / "goodreads-profile"
DEFAULT_OUTPUT_DIR = Path(__file__).parent / "output" / "goodreads"
# Vilka som hämtas är personuppgifter och ligger därför utanför repot (det är publikt).
DEFAULT_PROFILES_FILE = (
    Path.home() / "Dropbox/projekt/Clio-projekt/Clio-Reco/goodreads_profiles.json")
# Använd installerade Google Chrome (samma utseende som vanligt) i stället för Playwrights Chromium.
BROWSER_CHANNEL = "chrome"
PER_PAGE = 100
MAX_PAGES = 200
PAGE_TIMEOUT_MS = 60_000

# Goodreads visar betyg som text i title-attributet.
RATING_BY_TITLE = {
    "did not like it": 1,
    "it was ok": 2,
    "liked it": 3,
    "really liked it": 4,
    "it was amazing": 5,
}

CSV_FIELDS = [
    "profil", "goodreads_user_id", "book_id", "titel", "forfattare", "isbn",
    "isbn13", "betyg", "snittbetyg", "sidor", "utgivningsar", "datum_last",
    "datum_tillagd", "status", "hyllor", "recension", "url",
]
# Goodreads inbyggda exklusiva hyllor, för körning mot en enskild hylla.
STANDARD_STATUS_SHELVES = ("read", "to-read", "currently-reading")


@dataclass(frozen=True)
class Profile:
    key: str          # kort nyckel för --only och filnamn
    user_id: str      # Goodreads numeriska id
    slug: str         # delen efter id i URL:en
    relation: str     # fritext, hamnar i loggen

    @property
    def url(self) -> str:
        return f"{BASE_URL}/user/show/{self.user_id}-{self.slug}"


def load_profiles(path: Path) -> list[Profile]:
    """Läs profillistan. Kastar ValueError med en förklaring om filen inte går att använda."""
    try:
        entries = json.loads(path.read_text(encoding="utf-8-sig"))
        profiles = [Profile(**entry) for entry in entries]
    except (OSError, ValueError, TypeError) as error:
        raise ValueError(f"kunde inte läsa profilfilen {path}: {error}") from error
    if not profiles:
        raise ValueError(f"profilfilen {path} är tom")
    return profiles


# Körs i webbläsaren: plocka ut alla bokrader i klassiska listvyn.
EXTRACT_ROWS_JS = """
() => [...document.querySelectorAll('tr.bookalike')].map(tr => {
  const cell = c => tr.querySelector('td.field.' + c);
  const val = c => {
    const el = cell(c);
    if (!el) return '';
    const v = el.querySelector('.value') || el;
    return v.innerText.replace(/\\s+/g, ' ').trim();
  };
  const titleLink = tr.querySelector('td.field.title a');
  const stars = tr.querySelector('td.field.rating .readOnlyStars[title]');
  const dateRead = tr.querySelector('td.field.date_read .date_read_value');
  return {
    href: titleLink ? titleLink.getAttribute('href') : '',
    title: titleLink ? (titleLink.getAttribute('title') || titleLink.innerText).trim() : '',
    author: val('author'),
    isbn: val('isbn'),
    isbn13: val('isbn13'),
    rating_title: stars ? (stars.getAttribute('title') || '') : '',
    avg_rating: val('avg_rating'),
    pages: val('num_pages'),
    year: val('date_pub').includes('unknown') ? val('date_pub_edition') : val('date_pub'),
    date_read: dateRead ? dateRead.innerText.trim() : '',
    date_added: val('date_added'),
    review: val('review'),
  };
})
"""

# Körs i webbläsaren: profilens hyllor ur sidomenyn. Exklusiva hyllor (status)
# länkas med ?shelf=, egna taggar med ?tag=.
EXTRACT_SHELVES_JS = """
() => [...document.querySelectorAll('#paginatedShelfList .userShelf a')].map(a => {
  const params = new URL(a.href).searchParams;
  return {name: params.get('shelf') || params.get('tag') || '', is_status: params.has('shelf')};
}).filter(s => s.name && s.name !== '#ALL#')
"""


def _clean_isbn(raw: str) -> str:
    return re.sub(r"[^0-9Xx]", "", raw.replace("isbn13", "").replace("isbn", ""))


def _clean_number(raw: str) -> str:
    match = re.search(r"\d[\d.,]*", raw)
    return match.group(0).replace(",", ".") if match else ""


def _book_id(href: str) -> str:
    match = re.search(r"/book/show/(\d+)", href)
    return match.group(1) if match else ""


def _row_to_record(profile: Profile, row: dict) -> dict:
    href = row.get("href", "")
    return {
        "profil": profile.key,
        "goodreads_user_id": profile.user_id,
        "book_id": _book_id(href),
        "titel": row.get("title", ""),
        "forfattare": re.sub(r"^author\s*", "", row.get("author", "")),
        "isbn": _clean_isbn(row.get("isbn", "")),
        "isbn13": _clean_isbn(row.get("isbn13", "")),
        "betyg": RATING_BY_TITLE.get(row.get("rating_title", "").lower(), ""),
        "snittbetyg": _clean_number(row.get("avg_rating", "")),
        "sidor": _clean_number(row.get("pages", "")),
        "utgivningsar": (re.search(r"\d{4}", row.get("year", "")) or [""])[0],
        "datum_last": row.get("date_read", ""),
        "datum_tillagd": row.get("date_added", ""),
        "status": "",
        "hyllor": "",
        "recension": row.get("review", ""),
        "url": f"{BASE_URL}{href}" if href.startswith("/") else href,
    }


def _is_login_wall(page: Page) -> bool:
    return "/user/sign_in" in page.url or "/ap/signin" in page.url


def _goto_with_retry(page: Page, url: str, attempts: int = 3) -> None:
    """Goodreads hänger ibland vid första försöket — försök igen innan vi ger upp."""
    for attempt in range(1, attempts + 1):
        try:
            page.goto(url, timeout=PAGE_TIMEOUT_MS, wait_until="domcontentloaded")
            return
        except PlaywrightTimeout:
            logger.warning("Timeout vid %s (försök %d/%d)", url, attempt, attempts)
            if attempt == attempts:
                raise


def _list_url(profile: Profile, shelf: str, page_number: int) -> str:
    return (
        f"{BASE_URL}/review/list/{profile.user_id}"
        f"?shelf={quote(shelf)}&per_page={PER_PAGE}&page={page_number}&view=table"
        f"&sort=date_added&order=d"
    )


def _open_list(page: Page, url: str) -> None:
    """Öppna en listsida. Kastar RuntimeError vid inloggningsvägg."""
    _goto_with_retry(page, url)
    if _is_login_wall(page):
        raise RuntimeError("Inte inloggad — kör med --login först.")


def fetch_shelf(page: Page, profile: Profile, shelf: str, debug_dir: Path | None) -> list[dict]:
    """Hämta alla böcker på en hylla för en profil."""
    records: list[dict] = []
    for page_number in range(1, MAX_PAGES + 1):
        _open_list(page, _list_url(profile, shelf, page_number))
        try:
            page.wait_for_selector("tr.bookalike, #noReviews, .gr-blankState", timeout=PAGE_TIMEOUT_MS)
        except PlaywrightTimeout:
            logger.warning("%s sida %d: ingen bokrad hittades inom tidsgränsen", profile.key, page_number)
        rows = page.evaluate(EXTRACT_ROWS_JS)
        if not rows:
            if page_number == 1 and debug_dir is not None:
                debug_dir.mkdir(parents=True, exist_ok=True)
                dump = debug_dir / f"{profile.key}_sida1.html"
                dump.write_text(page.content(), encoding="utf-8")
                logger.warning("%s: 0 böcker, HTML sparad i %s", profile.key, dump)
            break
        records.extend(_row_to_record(profile, row) for row in rows)
        logger.info("%s sida %d: %d böcker (totalt %d)", profile.key, page_number, len(rows), len(records))
        if len(rows) < PER_PAGE:
            break
    return records


def merge_shelves(shelves: list[tuple[str, bool, list[dict]]]) -> list[dict]:
    """Slå ihop (hyllnamn, är_status, rader) till en rad per bok med status och hyllor."""
    books: dict[str, dict] = {}
    for name, is_status, records in shelves:
        for record in records:
            book = books.setdefault(record["book_id"] or record["url"], dict(record))
            if is_status:
                book["status"] = name
            names = [part for part in book["hyllor"].split(", ") if part]
            if name not in names:
                # Status först, taggarna efter.
                names.insert(0, name) if is_status else names.append(name)
            book["hyllor"] = ", ".join(names)
    return list(books.values())


def fetch_profile(page: Page, profile: Profile, shelf: str, debug_dir: Path | None) -> list[dict]:
    """Hämta en hylla, eller med ``all`` samtliga hyllor märkta med status och taggar."""
    if shelf != "all":
        is_status = shelf in STANDARD_STATUS_SHELVES
        return merge_shelves([(shelf, is_status, fetch_shelf(page, profile, shelf, debug_dir))])
    _open_list(page, _list_url(profile, "#ALL#", 1))
    try:
        page.wait_for_selector("#paginatedShelfList .userShelf a", timeout=PAGE_TIMEOUT_MS)
    except PlaywrightTimeout:
        logger.error("%s: hittade inga hyllor i sidomenyn", profile.key)
        raise
    found = page.evaluate(EXTRACT_SHELVES_JS)
    return merge_shelves([
        (entry["name"], entry["is_status"], fetch_shelf(page, profile, entry["name"], debug_dir))
        for entry in found
    ])


def write_csv(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # utf-8-sig så att Excel öppnar å/ä/ö rätt.
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS, delimiter=";")
        writer.writeheader()
        writer.writerows(records)


def run_login() -> None:
    """Öppna synlig webbläsare så att Fredrik kan logga in manuellt (inget lösenord hanteras av scriptet)."""
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(str(PROFILE_DIR), channel=BROWSER_CHANNEL, headless=False)
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(f"{BASE_URL}/user/sign_in")
        input("Logga in på Goodreads i fönstret som öppnades, tryck sedan Enter här...")
        context.close()
    logger.info("Sessionen sparad i %s", PROFILE_DIR)


def run_fetch(profiles: list[Profile], shelf: str, output_dir: Path, headed: bool, debug: bool) -> int:
    failures = 0
    all_records: list[dict] = []
    debug_dir = output_dir / "debug" if debug else None
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(str(PROFILE_DIR), channel=BROWSER_CHANNEL, headless=not headed)
        page = context.pages[0] if context.pages else context.new_page()
        for profile in profiles:
            try:
                records = fetch_profile(page, profile, shelf, debug_dir)
            except RuntimeError as error:
                logger.error("%s", error)
                context.close()
                return 1
            except PlaywrightTimeout:
                logger.exception("%s: timeout", profile.key)
                failures += 1
                continue
            write_csv(output_dir / f"goodreads_{profile.key}_{shelf}.csv", records)
            all_records.extend(records)
            logger.info("%s (%s): %d böcker sparade", profile.key, profile.relation, len(records))
        context.close()
    if all_records:
        write_csv(output_dir / f"goodreads_alla_{shelf}.csv", all_records)
    return 1 if failures else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--login", action="store_true", help="logga in manuellt och spara sessionen")
    parser.add_argument("--only", nargs="+", metavar="NYCKEL", help="bara dessa profiler (se --list)")
    parser.add_argument("--profiles", type=Path, default=DEFAULT_PROFILES_FILE, help="profilfil (JSON)")
    parser.add_argument("--shelf", default="read", help="hylla: read, to-read, currently-reading, all (standard: read)")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUTPUT_DIR, help="utmatningsmapp")
    parser.add_argument("--headless", action="store_true", help="dold webbläsare (Goodreads ger då ofta tom sida)")
    parser.add_argument("--debug", action="store_true", help="spara HTML om en profil ger 0 böcker")
    parser.add_argument("--list", action="store_true", help="lista konfigurerade profiler")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    if args.login:
        run_login()
        return 0
    try:
        profiles = load_profiles(args.profiles)
    except ValueError as error:
        parser.error(str(error))
    if args.list:
        for profile in profiles:
            print(f"{profile.key:16} {profile.user_id:>10}  {profile.relation:20} {profile.url}")
        return 0

    selected = profiles
    if args.only:
        known = {profile.key for profile in profiles}
        unknown = set(args.only) - known
        if unknown:
            parser.error(f"okända profiler: {', '.join(sorted(unknown))} (giltiga: {', '.join(sorted(known))})")
        selected = [profile for profile in profiles if profile.key in args.only]
    return run_fetch(selected, args.shelf, args.out, not args.headless, args.debug)


if __name__ == "__main__":
    sys.exit(main())
