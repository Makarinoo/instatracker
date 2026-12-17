"""Profile pictures for GET /api/avatar/{pk} (SPEC §7.4).

Instagram's picture URLs are signed and expire, so pictures are cached in
``data/avatars/{pk}.jpg`` (fresh for 7 days). A download only ever targets
Instagram's CDN hosts, without cookies, and is capped at 2 MB. When it fails
the stale file is served, else an SVG placeholder with the initials.
"""
from __future__ import annotations

import os
import re
import sqlite3
import threading
import time
import zlib
from pathlib import Path
from urllib.parse import urlsplit
from xml.sax.saxutils import escape

import httpx

from . import accounts, config, db

CACHE_TTL = 7 * 24 * 3600            # seconds a cached picture is considered fresh
MAX_BYTES = 2 * 1024 * 1024
TIMEOUT = 10.0
RETRY_FAILED_AFTER = 3600            # seconds before retrying a URL whose download failed
MAX_PARALLEL_DOWNLOADS = 4
ALLOWED_HOST_SUFFIXES = (".cdninstagram.com", ".fbcdn.net")
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/141.0.0.0 Safari/537.36 Edg/141.0.0.0")
SVG_TYPE = "image/svg+xml"

# Calm colours readable with white initials; red / green are kept for gains and losses in the UI.
_PALETTE = ("#6D5EF6", "#8B5CF6", "#A855F7", "#C04CF0", "#4F46E5", "#2563EB",
            "#0284C7", "#0E7490", "#0F766E", "#BE185D", "#C2410C", "#475569")
_PK_RE = re.compile(r"\d{1,40}")

_transport: httpx.BaseTransport | None = None
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()
_failures: dict[str, tuple[str, float]] = {}       # pk -> (url that failed, monotonic retry time)
_download_slots = threading.BoundedSemaphore(MAX_PARALLEL_DOWNLOADS)


def set_transport(transport: httpx.BaseTransport | None) -> None:
    """Route avatar downloads through `transport` (tests); None restores real HTTP."""
    global _transport
    _transport = transport
    _failures.clear()


def avatar(pk: str, *, transport: httpx.BaseTransport | None = None) -> tuple[bytes, str]:
    """(content, media type) of the account's picture, a cached copy, or a placeholder SVG."""
    pk = str(pk or "")
    if not _PK_RE.fullmatch(pk):                       # never build a path from an unexpected value
        return placeholder_svg(pk, ""), SVG_TYPE
    row = _account(pk)
    if row is None:
        return placeholder_svg(pk, ""), SVG_TYPE
    if config.is_demo():
        return placeholder_svg(pk, row["username"]), SVG_TYPE
    with _lock_for(pk):
        path = config.avatars_dir() / f"{pk}.jpg"
        cached = _read_cache(path)
        if cached is not None and _is_fresh(path):
            return cached, image_type(cached)
        content = _download(pk, row["profile_pic_url"] or "", transport or _transport)
        if content is not None:
            _write_cache(path, content)
            return content, image_type(content)
        if cached is not None:
            return cached, image_type(cached)
    return placeholder_svg(pk, row["username"]), SVG_TYPE


def placeholder_svg(pk: str, username: str) -> bytes:
    """Initials on a colour derived from the pk (stable across runs); '?' when the name is unknown."""
    text = _initials(username)
    colour = _PALETTE[zlib.crc32(str(pk).encode("utf-8")) % len(_PALETTE)]
    size = 52 if len(text) > 1 else 60
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="128" height="128" viewBox="0 0 128 128">'
        f'<rect width="128" height="128" fill="{colour}"/>'
        '<text x="64" y="64" dy="0.35em" text-anchor="middle" fill="#FFFFFF" '
        "font-family=\"'Segoe UI Variable', 'Segoe UI', system-ui, sans-serif\" "
        f'font-size="{size}" font-weight="600">{escape(text)}</text></svg>'
    )
    return svg.encode("utf-8")


def image_type(content: bytes) -> str:
    """Media type from the magic bytes (Instagram's CDN mostly serves JPEG, sometimes WebP)."""
    return _sniff(content) or "image/jpeg"


# --------------------------------------------------------------------------- #
# Internals
# --------------------------------------------------------------------------- #
def _initials(username: str) -> str:
    parts = [p for p in re.split(r"[._\-\s]+", (username or "").strip().lstrip("@")) if p]
    letters = (next((c for c in part if c.isalnum()), "") for part in parts[:2])
    return "".join(letters).upper() or "?"


def _sniff(content: bytes) -> str | None:
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    if content.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if content[4:8] == b"ftyp" and content[8:12] in (b"avif", b"avis"):
        return "image/avif"
    return None


def _account(pk: str) -> sqlite3.Row | None:
    try:
        with db.connection() as conn:
            return accounts.get_account(conn, pk)
    except sqlite3.Error:
        return None


def _lock_for(pk: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(pk, threading.Lock())


def _read_cache(path: Path) -> bytes | None:
    try:
        content = path.read_bytes()
    except OSError:
        return None
    return content if _sniff(content) else None


def _is_fresh(path: Path) -> bool:
    try:
        return time.time() - path.stat().st_mtime < CACHE_TTL
    except OSError:
        return False


def _write_cache(path: Path, content: bytes) -> None:
    tmp = path.with_name(f"{path.stem}.{threading.get_ident()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(content)
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass


def is_allowed_url(url: str) -> bool:
    """Only https URLs on Instagram's CDN hosts are ever downloaded."""
    try:
        parts = urlsplit(url or "")
        port = parts.port
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    return (parts.scheme == "https" and port in (None, 443)
            and any(host.endswith(suffix) for suffix in ALLOWED_HOST_SUFFIXES))


def _download(pk: str, url: str, transport: httpx.BaseTransport | None) -> bytes | None:
    if not is_allowed_url(url):
        return None
    failed = _failures.get(pk)
    if failed is not None and failed[0] == url and failed[1] > time.monotonic():
        return None                                    # same URL failed recently: don't hammer the CDN
    with _download_slots:
        content = _fetch(url, transport)
    if content is None:
        _failures[pk] = (url, time.monotonic() + RETRY_FAILED_AFTER)
    else:
        _failures.pop(pk, None)
    return content


def _fetch(url: str, transport: httpx.BaseTransport | None) -> bytes | None:
    headers = {"User-Agent": USER_AGENT, "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8"}
    chunks: list[bytes] = []
    try:
        with httpx.Client(transport=transport, timeout=TIMEOUT, follow_redirects=False, headers=headers) as client:
            with client.stream("GET", url) as response:
                content_type = response.headers.get("content-type", "").lower()
                declared = response.headers.get("content-length", "")
                if (response.status_code != 200 or (content_type and not content_type.startswith("image/"))
                        or (declared.isdigit() and int(declared) > MAX_BYTES)):
                    return None
                total = 0
                for chunk in response.iter_bytes():
                    total += len(chunk)
                    if total > MAX_BYTES:
                        return None
                    chunks.append(chunk)
    except (httpx.HTTPError, httpx.InvalidURL, httpx.StreamError, OSError, ValueError):
        return None
    content = b"".join(chunks)
    return content if _sniff(content) else None
