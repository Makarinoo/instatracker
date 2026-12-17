"""Small shared helpers: an overridable UTC clock, ISO dates, JSON, text folding."""
from __future__ import annotations

import json
import unicodedata
from datetime import datetime, timezone
from typing import Any, Callable

_clock: Callable[[], datetime] | None = None


# --------------------------------------------------------------------------- #
# Clock — every module must use these instead of datetime.now() so that demo
# seeding and tests can simulate time.
# --------------------------------------------------------------------------- #
def set_clock(fn: Callable[[], datetime] | None) -> None:
    """Override the clock (fn returns an aware datetime). None restores real time."""
    global _clock
    _clock = fn


def reset_clock() -> None:
    set_clock(None)


def utcnow() -> datetime:
    now = _clock() if _clock is not None else datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc).replace(microsecond=0)


def to_iso(dt: datetime) -> str:
    """Canonical storage format: '2026-11-09T14:03:12Z' (UTC, second precision)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def now_iso() -> str:
    return to_iso(utcnow())


def parse_iso(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def ts_to_iso(ts: int | float) -> str:
    return to_iso(datetime.fromtimestamp(float(ts), tz=timezone.utc))


def iso_to_ts(value: str) -> int:
    return int(parse_iso(value).timestamp())


# --------------------------------------------------------------------------- #
# JSON
# --------------------------------------------------------------------------- #
def json_dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def json_loads(value: str | bytes | None, default: Any = None) -> Any:
    if value is None or value == "":
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------- #
# Text
# --------------------------------------------------------------------------- #
def fold(text: str | None) -> str:
    """Case- and accent-insensitive form used for searching ('Élodie' -> 'elodie')."""
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()


def normalize_username(value: str) -> str:
    """Accept '@name', 'name', 'instagram.com/name/' or a full profile URL; return 'name' (lowercase)."""
    v = (value or "").strip()
    for prefix in ("https://", "http://"):
        if v.lower().startswith(prefix):
            v = v[len(prefix):]
    lowered = v.lower()
    for host in ("www.instagram.com/", "instagram.com/", "m.instagram.com/"):
        if lowered.startswith(host):
            v = v[len(host):]
            break
    v = v.split("?", 1)[0].split("#", 1)[0].strip("/")
    if v.startswith("_u/"):
        v = v[3:]
    v = v.split("/", 1)[0]
    return v.lstrip("@").strip().lower()
