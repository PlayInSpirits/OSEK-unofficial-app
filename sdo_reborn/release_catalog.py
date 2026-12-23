"""The fixed public release channel. No SDO session, student data or model calls."""
from __future__ import annotations

import json
import re
import time
import unicodedata
from html.parser import HTMLParser

import requests

from .diagnostic_log import logger

REPO = "PlayInSpirits/OSEK-unofficial-app"
API = f"https://api.github.com/repos/{REPO}/releases"
BASE = f"https://github.com/{REPO}/releases"
PART = r"(?:0|[1-9][0-9]{0,8})"
NUMBER = rf"{PART}\.{PART}(?:\.{PART})?"
TAG = re.compile(rf"OSEK-(Linux-)?v({NUMBER})")
LIMITS = {"windows": 512 * 1024**2, "linux": 500 * 1024**2}
CHECK_ERROR = "Не удалось проверить обновления. Повторите попытку."


def version(value):
    """1.6 == 1.6.0; 1.60 > 1.9. Deliberately reject prerelease/build suffixes."""
    if not isinstance(value, str) or not re.fullmatch(NUMBER, value):
        raise ValueError("Invalid version")
    parts = tuple(map(int, value.split(".")))
    return parts + (0,) * (3 - len(parts))


def normalized(value):
    return ".".join(map(str, version(value)))


class _Plain(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.suppressed = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "template", "pre", "svg"}:
            self.suppressed += 1
        if tag in {"li", "p", "br", "div"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style", "template", "pre", "svg"}:
            self.suppressed = max(0, self.suppressed - 1)
        if tag in {"li", "p", "div"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.suppressed:
            self.parts.append(data)


def plain_notes(body):
    if not isinstance(body, str):
        return []
    raw = re.sub(r"(?ms)^\s*(```|~~~).*?(?:^\s*\1[^\n]*$|\Z)", "", body[:32768])
    parser = _Plain()
    try:
        parser.feed(raw)
        parser.close()
    except (AssertionError, ValueError):
        # A malformed note is not a reason to block a valid update.
        return []
    items = []
    seen = set()
    omit_section = False
    for line in "".join(parser.parts).splitlines():
        # Leave prose, not headings, attribution, link destinations or commands.
        line = line.strip()
        if line.startswith("#"):
            heading = line.strip("#* :").casefold()
            omit_section = bool(re.search(r"установк|скачиван|для загрузки|как обновить|контрольн.{0,6}сумм|"
                                          r"download|install|checksums?|contributors?|artifacts?|full changelog", heading))
            continue
        if not line or omit_section or line.startswith(("|", "![", "[!", ">", "<")):
            continue
        line = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", line)
        line = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", line)
        line = re.sub(r"(?:\s+by\s+@[^\s]+(?:\s+in\s+.*)?$|https?://\S+)", "", line, flags=re.I)
        line = re.sub(r"^\s*(?:[-*+•]|\d+[.)])\s+", "", line)
        line = line.translate(str.maketrans("", "", "*_`~<>"))
        line = " ".join("".join(c if not unicodedata.category(c).startswith("C") else " " for c in line).split()).strip(" -:;")
        if (len(line) < 4 or re.fullmatch(r"(?:Full changelog|What's (?:new|changed)|Changes|"
                r"Changelog|Что нового|Изменения|Исправления|Новое|Новые возможности|"
                r"Список изменений|Полный список изменений|New contributors|Bug fixes|Features)", line, re.I)
                or re.match(r"^(?:Full changelog|New contributors|Полный список изменений|sha256)\b", line, re.I)):
            continue
        if len(line) > 144:
            cut = line[:143].rsplit(" ", 1)[0]
            line = (cut if len(cut) >= 70 else line[:143]).rstrip(" ,;:") + "…"
        if line.casefold() not in seen:
            items.append(line)
            seen.add(line.casefold())
    return items


def _pages():
    # Build every URL ourselves; an untrusted pagination URL is never followed.
    rows = []
    total_bytes = 0
    until = time.monotonic() + 18
    for page in range(1, 51):
        remaining = until - time.monotonic()
        if remaining <= 0:
            break
        with requests.get(API, params={"per_page": 100, "page": page}, allow_redirects=False, stream=True,
                          headers={"Accept": "application/vnd.github+json", "User-Agent": "OSEK-Updates"},
                          timeout=(min(3, remaining), min(6, remaining))) as response:
            if isinstance(response.status_code, int) and not 200 <= response.status_code < 300:
                raise ValueError("Release index unavailable")
            response.raise_for_status()
            payload = bytearray()
            for chunk in response.iter_content(64 * 1024):
                total_bytes += len(chunk)
                if (time.monotonic() >= until or total_bytes > 32*1024**2
                        or len(payload) + len(chunk) > 16*1024**2):
                    raise ValueError("Release index exceeds limits")
                payload.extend(chunk)
            batch = json.loads(payload)
            if not isinstance(batch, list) or len(batch) > 100:
                raise ValueError("Malformed release index")
            rows.extend(row for row in batch if isinstance(row, dict))
            if "next" not in response.links:
                return rows
    # Incomplete index must not be presented as complete, including rate-limited GitHub.
    raise ValueError("Incomplete release index")


def _entries(rows, platform):
    for row in rows:
        tag = row.get("tag_name")
        if row.get("published_at", True) is None or row.get("draft") is not False or row.get("prerelease") is not False or not isinstance(tag, str):
            continue
        match = TAG.fullmatch(tag)
        if not match or (match[1] and platform != "linux"):
            continue
        yield version(match[2]), match, row


def _asset(row, match, platform):
    raw = match[2]
    full = normalized(raw)
    name = f"OSEK-Windows-v{raw}.zip" if platform == "windows" else f"OSEK-Linux-v{full}-x86_64.tar.gz"
    assets = row.get("assets")
    for item in assets if isinstance(assets, list) else ():
        if not isinstance(item, dict) or item.get("name") != name or item.get("state") != "uploaded":
            continue
        size, digest = item.get("size"), item.get("digest")
        if (type(size) is not int or not 0 < size <= LIMITS[platform] or not isinstance(digest, str)
                or not re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest)):
            continue
        tag = match[0]
        result = {"ok": True, "version": full, "tag": tag, "size": size, "url": f"{BASE}/tag/{tag}"}
        digest = digest[7:].lower()
        if platform == "linux":
            result["digest"] = digest
        else:
            result.update(sha256=digest, asset=f"{BASE}/download/{tag}/{name}")
        return result
    return None


def valid_cached(release, installed, platform):
    """Validate all disk-restored parameters before reading a cached archive or calling a worker."""
    if not isinstance(release, dict):
        return False
    try:
        tag, target = release["tag"], release["version"]
        match = TAG.fullmatch(tag)
        if (not match or (match[1] and platform == "windows") or normalized(match[2]) != target
                or version(target) <= version(installed)):
            return False
        digest = release.get("digest" if platform == "linux" else "sha256", "")
        if (not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest)
                or type(release.get("size")) is not int or not 0 < release["size"] <= LIMITS[platform]):
            return False
        return platform == "linux" or release.get("asset") == f"{BASE}/download/{tag}/OSEK-Windows-v{match[2]}.zip"
    except (ValueError, KeyError, TypeError):
        return False


def notes_for(rows, old, target, platform):
    latest = version(target)
    lower = version(old) if old else None
    by_version = {}
    for number, _, row in _entries(rows, platform):
        if (lower is None and number != latest) or not ((lower is None or number > lower) and number <= latest):
            continue
        bucket = by_version.setdefault(number, [])
        for item in plain_notes(row.get("body")):
            if item.casefold() not in {saved.casefold() for saved in bucket}:
                bucket.append(item)
    # First give each version one chance. Then fill remaining slots with other
    # notes; if many releases were crossed, sample across the *whole* interval.
    unique = []
    seen = set()
    for i in range(max((len(lines) for lines in by_version.values()), default=0)):
        for number in sorted(by_version):
            lines = by_version[number]
            if i < len(lines) and lines[i].casefold() not in seen:
                unique.append(lines[i])
                seen.add(lines[i].casefold())
    firsts = []
    for number in sorted(by_version):
        lines = by_version[number]
        if lines and lines[0].casefold() not in {i.casefold() for i in firsts}:
            firsts.append(lines[0])
    items = unique[:3] if len(firsts) <= 3 else [firsts[0], firsts[len(firsts)//2], firsts[-1]]
    return {"items": items, "more": max(0, len(unique)-len(items)),
            "partial": lower is None or latest not in by_version or any(not v for v in by_version.values())}


def check_release(installed, platform):
    try:
        best = version(installed)
        rows = _pages()
        result = {"ok": True}
        for number, match, row in _entries(rows, platform):
            if number <= best:
                continue
            candidate = _asset(row, match, platform)
            if candidate:
                best, result = number, candidate
        if "version" in result:
            result["notes"] = notes_for(rows, installed, result["version"], platform)
        return result
    except (requests.RequestException, ValueError, TypeError) as error:
        logger.warning("release_check_failed type=%s", type(error).__name__)
        return {"ok": False, "error": CHECK_ERROR}


def history(old, target, platform):
    try:
        return notes_for(_pages(), old, target, platform)
    except (requests.RequestException, ValueError, TypeError):
        return {"items": [], "more": 0, "partial": True}
