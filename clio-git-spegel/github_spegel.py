#!/usr/bin/env python3
"""Nattlig spegling av privata GitHub-repon som bevarar överskriven historik.

Grenar och taggar hämtas till nakna repon. Skrivs en ref om på GitHub sparas
det gamla värdet under refs/bevarat/<tid>/. Inget rensas bort.

Miljövariabler:
    SPEGEL_KATALOG     målkatalog (obligatorisk)
    SPEGEL_UTAN_AGARE  kommaseparerade ägare som inte ska speglas
    SPEGEL_HC_URL      valfri healthchecks-adress

Autentisering sker med den inloggade gh-klienten. Ingen token lagras här.
"""
import logging
import os
import subprocess
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

REFSPECS = ("+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*")
CREDENTIAL_HELPER = "!gh auth git-credential"
TIMEOUT_SECONDS = 1800

logger = logging.getLogger("github_spegel")


def run_git(repo_path: Path, *arguments: str, check: bool = True) -> subprocess.CompletedProcess:
    command = ["git", "-c", "credential.helper=", "-c", f"credential.helper={CREDENTIAL_HELPER}",
               "-C", str(repo_path), *arguments]
    return subprocess.run(command, check=check, capture_output=True, text=True,
                          timeout=TIMEOUT_SECONDS)


def list_private_repos(excluded_owners: set) -> list:
    command = ["gh", "api", "--paginate",
               "user/repos?per_page=100&affiliation=owner,collaborator,organization_member",
               "--jq", ".[] | select(.private) | .full_name"]
    result = subprocess.run(command, check=True, capture_output=True, text=True,
                            timeout=TIMEOUT_SECONDS)
    return [name for name in result.stdout.split()
            if name.split("/")[0].lower() not in excluded_owners]


def read_refs(repo_path: Path) -> dict:
    output = run_git(repo_path, "for-each-ref", "--format=%(refname) %(objectname)",
                     "refs/heads", "refs/tags").stdout
    return dict(line.split(" ") for line in output.splitlines())


def is_fast_forward(repo_path: Path, old: str, new: str) -> bool:
    return run_git(repo_path, "merge-base", "--is-ancestor", old, new, check=False).returncode == 0


def preserve_rewritten(repo_path: Path, before: dict, stamp: str) -> list:
    """Sparar gamla värden för omskrivna refs och returnerar deras namn."""
    after = read_refs(repo_path)
    rewritten = []
    for ref, old in before.items():
        new = after.get(ref, old)
        if new == old:
            continue
        if ref.startswith("refs/tags/") or not is_fast_forward(repo_path, old, new):
            run_git(repo_path, "update-ref", f"refs/bevarat/{stamp}/{ref[5:]}", old)
            rewritten.append(ref)
    return rewritten


def mirror_repo(url: str, repo_path: Path, stamp: str) -> list:
    if not (repo_path / "HEAD").exists():
        repo_path.mkdir(parents=True, exist_ok=True)
        run_git(repo_path, "init", "--bare", "--quiet")
        run_git(repo_path, "config", "gc.auto", "0")
    before = read_refs(repo_path)
    run_git(repo_path, "fetch", "--quiet", "--no-tags", url, *REFSPECS)
    return preserve_rewritten(repo_path, before, stamp)


def ping(url: str) -> None:
    if not url:
        return
    try:
        urllib.request.urlopen(url, timeout=30).close()
    except OSError as error:
        logger.warning("Healthcheck-anropet misslyckades: %s", error)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    root = Path(os.environ["SPEGEL_KATALOG"])
    excluded = {owner.strip().lower()
                for owner in os.environ.get("SPEGEL_UTAN_AGARE", "").split(",") if owner.strip()}
    hc_url = os.environ.get("SPEGEL_HC_URL", "")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    repos = list_private_repos(excluded)
    failures = 0
    for name in repos:
        try:
            rewritten = mirror_repo(f"https://github.com/{name}.git", root / f"{name}.git", stamp)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
            failures += 1
            logger.error("%s misslyckades: %s", name, getattr(error, "stderr", None) or error)
            continue
        for ref in rewritten:
            logger.warning("OMSKRIVEN %s %s (gamla värdet sparat)", name, ref)
    logger.info("Klar: %d repon, %d fel", len(repos), failures)
    # En tom lista tyder på att inloggningen tappat behörighet
    is_ok = bool(repos) and failures == 0
    ping(hc_url if is_ok else hc_url and f"{hc_url}/fail")
    return 0 if is_ok else 1


if __name__ == "__main__":
    sys.exit(main())
