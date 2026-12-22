"""
upstream.py — hämta senaste releaser från uppströmskällor.

Käll-typer (fältet `upstream.type` i registry.yaml):
    github_release   GitHub Releases (utan drafts/prereleases), med release notes
    github_tags      GitHub-taggar (för projekt utan Releases), bara stabila taggar
    endoflife        endoflife.date — senaste patch i en cykel, EOL-datum och nyare cykler
    github_branch    senaste commit-datum på en gren (för rullande releaser som Odoo)

`http_get` är injicerbar så att testerna slipper nätverk.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Callable

from versions import Release, Upstream, expand_cycle, is_stable_tag, parse_date, parse_version

GITHUB_API = "https://api.github.com"
ENDOFLIFE_API = "https://endoflife.date/api"
NOTES_MAX_CHARS = 4000


class UpstreamError(Exception):
    pass


def http_get_json(url: str, timeout: int = 20, retries: int = 1):
    """GET som JSON. Skickar GITHUB_TOKEN om det finns (höjer rate limit). None vid 404."""
    headers = {"User-Agent": "clio-versionwatch", "Accept": "application/json"}
    token = os.environ.get("GITHUB_TOKEN")
    if token and "api.github.com" in url:
        headers["Authorization"] = f"Bearer {token}"
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            last = exc
        except Exception as exc:  # noqa: BLE001
            last = exc
        if attempt < retries:
            time.sleep(2)
    raise UpstreamError(f"{url}: {last}")


def _github_releases(repo: str, http_get: Callable) -> list[Release]:
    data = http_get(f"{GITHUB_API}/repos/{repo}/releases?per_page=30")
    if data is None:
        raise UpstreamError(f"{repo}: inga releaser (404)")
    out = []
    for item in data:
        if item.get("draft") or item.get("prerelease"):
            continue
        tag = item.get("tag_name") or ""
        if not is_stable_tag(tag):
            continue
        notes = (item.get("body") or "")[:NOTES_MAX_CHARS]
        out.append(Release(tag, (item.get("published_at") or "")[:10], notes, item.get("html_url") or ""))
    return out


def _github_tags(repo: str, http_get: Callable) -> list[Release]:
    data = http_get(f"{GITHUB_API}/repos/{repo}/tags?per_page=100")
    if data is None:
        raise UpstreamError(f"{repo}: inga taggar (404)")
    return [Release(t["name"], url=f"https://github.com/{repo}/releases/tag/{t['name']}")
            for t in data if is_stable_tag(t.get("name", ""))]


def _endoflife(spec: dict, running: tuple[int, ...] | None, http_get: Callable) -> Upstream:
    cycles = http_get(f"{ENDOFLIFE_API}/{spec['product']}.json")
    if cycles is None:
        raise UpstreamError(f"endoflife.date saknar produkten {spec['product']!r}")
    out = Upstream()
    wanted = expand_cycle(spec.get("cycle", "{major}"), running) if running else spec.get("cycle")
    found = False
    for cycle in cycles:
        name = str(cycle.get("cycle"))
        latest = str(cycle.get("latest") or name)
        if name == wanted:
            found = True
            out.releases.append(Release(latest, cycle.get("latestReleaseDate") or "",
                                        url=f"https://endoflife.date/{spec['product']}"))
            eol = cycle.get("eol")
            out.eol = parse_date(eol) if isinstance(eol, str) else None
        elif running and (parse_version(name) or (0,))[0] > running[0]:
            out.releases.append(Release(latest, cycle.get("releaseDate") or "",
                                        url=f"https://endoflife.date/{spec['product']}"))
    if wanted and not found:
        raise UpstreamError(f"cykeln {wanted!r} finns inte hos endoflife.date/{spec['product']}")
    return out


def _github_branch(spec: dict, http_get: Callable) -> Upstream:
    repo = spec["repo"]
    commit = http_get(f"{GITHUB_API}/repos/{repo}/commits/{spec['branch']}")
    if commit is None:
        raise UpstreamError(f"{repo}: grenen {spec['branch']} saknas")
    when = ((commit.get("commit") or {}).get("committer") or {}).get("date")
    out = Upstream(branch_date=parse_date(when))
    if spec.get("next_branch"):
        out.next_branch_exists = http_get(f"{GITHUB_API}/repos/{repo}/branches/{spec['next_branch']}") is not None
    return out


def fetch_upstream(spec: dict, running: tuple[int, ...] | None = None,
                   http_get: Callable = http_get_json) -> Upstream:
    kind = spec.get("type")
    if kind == "github_release":
        return Upstream(releases=_github_releases(spec["repo"], http_get))
    if kind == "github_tags":
        return Upstream(releases=_github_tags(spec["repo"], http_get))
    if kind == "endoflife":
        return _endoflife(spec, running, http_get)
    if kind == "github_branch":
        return _github_branch(spec, http_get)
    raise UpstreamError(f"okänd upstream-typ: {kind!r}")
