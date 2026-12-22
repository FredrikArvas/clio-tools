"""
probes.py — läs körande version från en tjänst på servern.

Probe-typer (fältet `probe.type` i registry.yaml):
    docker_exec   kör ett kommando i containern, plocka versionen med regex
    docker_label  läser en image-label (default org.opencontainers.image.version)
    http          GET mot ett API, versionen via regex eller json-fält
    cmd           kör ett kommando på värden

Regexet ska ha en grupp (versionen). En namngiven grupp `build` tolkas som byggdatum.
Alla externa anrop går via injicerbara funktioner så att testerna slipper server.
"""

from __future__ import annotations

import json
import re
import subprocess
import urllib.request
from typing import Callable

from versions import Reading, parse_date

DEFAULT_LABEL = "org.opencontainers.image.version"
TIMEOUT_S = 30


class ProbeError(Exception):
    pass


def run_command(argv: list[str], timeout: int = TIMEOUT_S) -> str:
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError as exc:
        raise ProbeError(f"kommandot finns inte: {argv[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ProbeError(f"timeout efter {timeout} s: {' '.join(argv[:3])}") from exc
    out = (done.stdout or "") + (done.stderr or "")
    if done.returncode != 0:
        raise ProbeError(f"exit {done.returncode}: {out.strip()[:200]}")
    return out


def http_get_text(url: str, timeout: int = 10) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "clio-versionwatch"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read().decode("utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001 — allt nätverksfel blir ProbeError
        raise ProbeError(f"HTTP-fel mot {url}: {exc}") from exc


def _json_path(data, path: str):
    for part in path.split("."):
        data = data[part]
    return data


def _extract(text: str, regex: str | None) -> Reading:
    if not regex:
        value = text.strip().splitlines()[0] if text.strip() else ""
        if not value:
            raise ProbeError("tomt svar")
        return Reading(value)
    match = re.search(regex, text)
    if not match:
        raise ProbeError(f"regex {regex!r} matchade inte: {text.strip()[:120]!r}")
    groups = match.groupdict()
    version = groups.get("version") or match.group(1)
    return Reading(version, build_date=parse_date(groups.get("build")))


def read_version(spec: dict, host: str = "localhost",
                 run: Callable[[list[str]], str] = run_command,
                 http: Callable[[str], str] = http_get_text) -> Reading:
    kind = spec.get("type")
    regex = spec.get("regex")

    if kind == "docker_exec":
        out = run(["docker", "exec", spec["container"], "sh", "-c", spec["cmd"]])
        return _extract(out, regex)

    if kind == "docker_label":
        label = spec.get("label", DEFAULT_LABEL)
        fmt = '{{index .Config.Labels "%s"}}' % label
        out = run(["docker", "inspect", "--format", fmt, spec["container"]]).strip()
        if not out or out == "<no value>":
            raise ProbeError(f"label {label} saknas på {spec['container']}")
        return _extract(out, regex)

    if kind == "http":
        text = http(spec["url"].replace("{host}", host))
        if spec.get("json"):
            try:
                text = str(_json_path(json.loads(text), spec["json"]))
            except (ValueError, KeyError, TypeError) as exc:
                raise ProbeError(f"json-fältet {spec['json']} saknas: {exc}") from exc
        return _extract(text, regex)

    if kind == "cmd":
        return _extract(run(["sh", "-c", spec["cmd"]]), regex)

    raise ProbeError(f"okänd probe-typ: {kind!r}")
