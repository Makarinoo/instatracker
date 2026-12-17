"""JSON-ready read models used by the HTTP API (docs/SPEC.md §6.2 and §9).

Every public function takes an open sqlite3 connection and returns plain dicts
and lists made of str, int, float, bool and None only. Only :func:`mark_seen`
and :func:`set_flags` write; the caller commits.

Export and engagement data are read straight from their tables
(``export_imports`` / ``export_relations`` and ``engagement_*``): this module
never imports export_import.py, engagement.py or jobs.py.

The UI calls these functions on every page, so per-item data (first-seen
dates, flags, export dates, "new" markers) is always fetched with one grouped
query per list, never one query per account.
"""
from __future__ import annotations

import csv
import functools
import io
import re
import sqlite3
from datetime import datetime, timezone
from typing import Iterable, Iterator, Mapping, Sequence

from . import accounts, db, diff, util
from .accounts import account_ref
from .errors import NotFoundLocal, UserError

# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #
LISTS: tuple[str, ...] = ("not_following_back", "fans", "mutuals", "followers", "following")
SORTS: tuple[str, ...] = ("recent", "oldest", "alpha", "since")
COUNT_KEYS: tuple[str, ...] = ("followers", "following", "mutuals", "not_following_back", "fans")

# Snapshot list giving an item its position, first-seen date and export date.
_SOURCE_LIST = {"followers": "followers", "fans": "followers", "mutuals": "followers",
                "following": "following", "not_following_back": "following"}
# Export kind holding the exact date for each snapshot list.
_EXPORT_KIND = {"followers": "follower", "following": "following"}
# Events of the shown scan that make an item "Nouveau" in each list.
_NEW_EVENT_TYPES = {"followers": ("follower_gained",), "fans": ("follower_gained",),
                    "mutuals": ("follower_gained", "following_added"),
                    "following": ("following_added",), "not_following_back": ("following_added",)}
# events.type -> key of Overview.last_changes.events (docs/SPEC.md §9.5)
_CHANGE_KEYS = {"follower_gained": "followers_gained", "follower_lost": "followers_lost",
                "following_added": "following_added", "following_removed": "following_removed",
                "username_changed": "username_changed"}
_FOLLOWER_EVENTS = ("follower_gained", "follower_lost")

CSV_HEADER = ("Nom d'utilisateur", "Nom complet", "Vérifié", "Privé", "Lien", "Depuis")
FOLLOW_UNFOLLOW_NOTE = ("La précision dépend de la fréquence des scans : les dates sont celles des scans "
                        "qui ont vu le changement, et un aller-retour entre deux scans passe inaperçu.")
NOTE_MAX_LENGTH = 2000
MAX_PAGE_SIZE = 10_000
MAX_EVENTS_PAGE = 500
MAX_SEARCH_RESULTS = 100

MSG_UNKNOWN_TARGET = "Ce profil n'est pas suivi dans InstaTracker."
MSG_UNKNOWN_ACCOUNT = "Ce compte est inconnu d'InstaTracker."
MSG_NO_SCAN = "Aucun scan pour l'instant."
MSG_INCOMPLETE = "Le dernier scan est incomplet : certaines personnes peuvent manquer dans les listes."
MSG_FAILED = "Le dernier scan a échoué."

_ACCOUNT_COLS = "a.pk, a.username, a.full_name, a.is_private, a.is_verified, a.status"
_TARGET_COLS = """t.pk, t.is_me, t.added_at, t.auto_scan, t.followers_count, t.following_count,
       t.media_count, t.biography, t.followed_by_viewer, t.follows_viewer, t.is_accessible,
       t.profile_fetched_at, t.last_seen_event_id, a.username, a.full_name, a.is_private,
       a.is_verified, a.status"""
# Display scan of target `t` (docs/SPEC.md §3): latest baseline, else latest incomplete scan.
_DISPLAY_ID_SQL = """COALESCE(
    (SELECT s.id FROM scans s WHERE s.target_pk = t.pk AND s.status = 'complete' AND s.suspicious = 0
     ORDER BY s.id DESC LIMIT 1),
    (SELECT s.id FROM scans s WHERE s.target_pk = t.pk AND s.status = 'incomplete'
     ORDER BY s.id DESC LIMIT 1))"""
_EVENT_SELECT = f"""SELECT e.id, e.type, e.target_pk, e.scan_id, e.prev_scan_id, e.detected_at,
       e.username AS event_username, e.old_username, e.reason, {_ACCOUNT_COLS}
FROM events e JOIN accounts a ON a.pk = e.account_pk"""

_WORD_START = re.compile(r"[\s._\-'’]")
_EPOCH = datetime.min.replace(tzinfo=timezone.utc)


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
@functools.lru_cache(maxsize=65_536)
def _fold_cached(text: str) -> str:
    return util.fold(text)


def _fold(text: str | None) -> str:
    return _fold_cached(text or "")


def _fold_query(q: str | None) -> str:
    """Folded search term; a leading '@' is ignored ('@Léa' finds 'lea.voyages')."""
    return _fold((q or "").strip().lstrip("@").strip())


def _chunks(items: Sequence, size: int = 500) -> Iterator[Sequence]:
    for i in range(0, len(items), size):
        yield items[i:i + size]


def _marks(n: int) -> str:
    return ",".join("?" * n)


def _opt_bool(value) -> bool | None:
    return None if value is None else bool(value)


def _dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return util.parse_iso(value)
    except (TypeError, ValueError):
        return None


def _iso_from_ts(ts) -> str | None:
    """Unix seconds -> ISO; None when absent or not a usable date (bad export data never crashes a page)."""
    if ts is None:
        return None
    try:
        return util.ts_to_iso(ts)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _int(value, default: int, *, lo: int, hi: int | None = None, name: str = "") -> int:
    if value is None or value == "":
        number = default
    else:
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise UserError(f"Paramètre invalide : {name or value}.") from None
    number = max(lo, number)
    return number if hi is None else min(hi, number)


def _num(n: int) -> str:
    """French thousands separator (narrow no-break space): 1 234."""
    return f"{n:,}".replace(",", " ")


def _flags_of(row: Mapping) -> dict:
    return {"whitelisted": bool(row["whitelisted"]), "handled": bool(row["handled"]), "note": row["note"] or ""}


def _stub_ref(pk: str, username: str) -> dict:
    """AccountRef for an account missing from `accounts` (should not happen thanks to foreign keys)."""
    return {"pk": str(pk), "username": username, "full_name": "", "is_private": False, "is_verified": False,
            "avatar": accounts.avatar_url(str(pk)), "status": "active"}


# --------------------------------------------------------------------------- #
# Shared lookups
# --------------------------------------------------------------------------- #
def _require_target(conn: sqlite3.Connection, pk) -> sqlite3.Row:
    row = conn.execute(f"SELECT {_TARGET_COLS} FROM targets t JOIN accounts a ON a.pk = t.pk WHERE t.pk = ?",
                       (str(pk),)).fetchone()
    if row is None:
        raise NotFoundLocal(MSG_UNKNOWN_TARGET)
    return row


def _scan_rows(conn: sqlite3.Connection, ids: Iterable[int | None]) -> dict[int, sqlite3.Row]:
    wanted = sorted({int(i) for i in ids if i is not None})
    rows: dict[int, sqlite3.Row] = {}
    for chunk in _chunks(wanted):
        for r in conn.execute(f"SELECT * FROM scans WHERE id IN ({_marks(len(chunk))})", list(chunk)):
            rows[r["id"]] = r
    return rows


def _counts(conn: sqlite3.Connection, scan_row: Mapping) -> dict:
    """The five list sizes of a scan: its stored summary, else computed from its edges."""
    summary = util.json_loads(scan_row["summary_json"])
    if isinstance(summary, dict) and all(isinstance(summary.get(k), int) for k in COUNT_KEYS):
        return {k: summary[k] for k in COUNT_KEYS}
    return diff.snapshot_counts(conn, scan_row["id"])


def _list_pks(conn: sqlite3.Connection, scan_id: int | None, list_name: str) -> set[str]:
    if scan_id is None:
        return set()
    return {r[0] for r in conn.execute("SELECT account_pk FROM scan_edges WHERE scan_id = ? AND list = ?",
                                       (int(scan_id), list_name))}


def _accounts_by_pk(conn: sqlite3.Connection, pks: Iterable[str]) -> dict[str, sqlite3.Row]:
    wanted = sorted({str(p) for p in pks})
    rows: dict[str, sqlite3.Row] = {}
    for chunk in _chunks(wanted):
        for r in conn.execute(f"SELECT {_ACCOUNT_COLS} FROM accounts a WHERE a.pk IN ({_marks(len(chunk))})",
                              list(chunk)):
            rows[r["pk"]] = r
    return rows


def _accounts_by_usernames(conn: sqlite3.Connection, usernames: Iterable[str]) -> dict[str, sqlite3.Row]:
    """Lowercase username -> account row, matching current usernames first, then past ones.

    Instagram usernames are lowercase, so exact (index-friendly) comparisons are used.
    """
    names = sorted({(u or "").lower() for u in usernames if u})
    found: dict[str, sqlite3.Row] = {}
    for chunk in _chunks(names):
        for r in conn.execute(f"SELECT {_ACCOUNT_COLS} FROM accounts a WHERE a.username IN ({_marks(len(chunk))}) "
                              "ORDER BY a.last_seen_at DESC", list(chunk)):
            found.setdefault(r["username"].lower(), r)
    missing = [n for n in names if n not in found]
    for chunk in _chunks(missing):
        for r in conn.execute(
            f"""SELECT h.username AS past_username, {_ACCOUNT_COLS}
                FROM username_history h JOIN accounts a ON a.pk = h.pk
                WHERE h.username IN ({_marks(len(chunk))}) ORDER BY h.last_seen_at DESC""", list(chunk)):
            found.setdefault(r["past_username"].lower(), r)
    return found


def _first_seen(conn: sqlite3.Connection, target_pk: str, list_name: str) -> dict[str, str]:
    """pk -> first finished_at of a scan of the target whose `list_name` contains it (one grouped query)."""
    return {r[0]: r[1] for r in conn.execute(
        """SELECT e.account_pk, MIN(s.finished_at)
           FROM scans s JOIN scan_edges e ON e.scan_id = s.id
           WHERE s.target_pk = ? AND e.list = ? AND s.finished_at IS NOT NULL
           GROUP BY e.account_pk""", (str(target_pk), list_name))}


def _display_ids(conn: sqlite3.Connection) -> dict[str, int | None]:
    return {r[0]: r[1] for r in conn.execute(f"SELECT t.pk, {_DISPLAY_ID_SQL} FROM targets t")}


def display_scan_id(conn: sqlite3.Connection, target_pk: str) -> int | None:
    """Latest baseline of the target; if none, its latest incomplete scan; else None."""
    row = conn.execute(f"SELECT {_DISPLAY_ID_SQL} FROM targets t WHERE t.pk = ?", (str(target_pk),)).fetchone()
    return row[0] if row else None


def _resolve_scan(conn: sqlite3.Connection, target_pk: str, scan_id: int | None) -> sqlite3.Row | None:
    if scan_id is None:
        sid = display_scan_id(conn, target_pk)
        return diff.get_scan(conn, sid) if sid is not None else None
    row = diff.get_scan(conn, _int(scan_id, 0, lo=0, name="scan_id"))
    if row["target_pk"] != str(target_pk):
        raise NotFoundLocal("Scan introuvable pour ce profil.")
    return row


# --------------------------------------------------------------------------- #
# Official export (read directly from export_imports / export_relations)
# --------------------------------------------------------------------------- #
def _latest_import(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM export_imports ORDER BY id DESC LIMIT 1").fetchone()


def _export_dates(conn: sqlite3.Connection, kind: str, usernames_by_pk: Mapping[str, str]) -> dict[str, str]:
    """pk -> ISO date of the latest export's `kind` row for that account.

    The export lists usernames (lowercase): an account matches by its current
    username first, else by its most recent past username. Accounts without a
    match, or whose row has no timestamp, are absent from the result.
    """
    imp = _latest_import(conn)
    if imp is None or not usernames_by_pk:
        return {}
    exported = {str(r[0]).lower(): r[1] for r in conn.execute(
        "SELECT username, timestamp FROM export_relations WHERE import_id = ? AND kind = ?", (imp["id"], kind))}
    if not exported:
        return {}
    result: dict[str, str] = {}
    undecided: list[str] = []
    for pk, username in usernames_by_pk.items():
        key = (username or "").lower()
        if key in exported:
            iso = _iso_from_ts(exported[key])
            if iso is not None:
                result[pk] = iso
        else:
            undecided.append(pk)
    decided: set[str] = set()
    for chunk in _chunks(undecided):
        for r in conn.execute(f"""SELECT pk, username FROM username_history WHERE pk IN ({_marks(len(chunk))})
                                  ORDER BY last_seen_at DESC""", list(chunk)):
            key = str(r["username"]).lower()
            if r["pk"] in decided or key not in exported:
                continue
            decided.add(r["pk"])
            iso = _iso_from_ts(exported[key])
            if iso is not None:
                result[r["pk"]] = iso
    return result


def _account_export_dates(conn: sqlite3.Connection, usernames: Sequence[str]) -> dict[str, str | None]:
    """kind -> ISO date for one account known under `usernames` (current first, then past ones)."""
    imp = _latest_import(conn)
    names = list(dict.fromkeys(u.lower() for u in usernames if u))
    if imp is None or not names:
        return {}
    by_kind: dict[str, dict[str, int | None]] = {}
    for chunk in _chunks(names):
        for r in conn.execute(f"""SELECT kind, username, timestamp FROM export_relations
                                  WHERE import_id = ? AND username IN ({_marks(len(chunk))})""",
                              [imp["id"], *chunk]):
            by_kind.setdefault(r["kind"], {})[str(r["username"]).lower()] = r["timestamp"]
    result: dict[str, str | None] = {}
    for kind, rows in by_kind.items():
        for name in names:
            if name in rows:
                result[kind] = _iso_from_ts(rows[name])
                break
    return result


def _import_summary(conn: sqlite3.Connection, imp: sqlite3.Row) -> dict:
    """ImportSummary (docs/SPEC.md §7.2) built from the stored rows.

    Same rules as export_import.import_summary() (which this module must not
    import), so /api/import and /api/pending-requests always agree.
    """
    counts = util.json_loads(imp["counts_json"], {})
    if not isinstance(counts, dict):
        counts = {}
    known = {str(r[0]).lower() for r in conn.execute(
        "SELECT username FROM accounts UNION SELECT username FROM username_history")}
    matched = {"follower": 0, "following": 0}
    for kind in matched:
        matched[kind] = sum(1 for (name,) in conn.execute(
            "SELECT username FROM export_relations WHERE import_id = ? AND kind = ?", (imp["id"], kind))
            if str(name).lower() in known)
    owner = imp["owner_username"]
    owner_matches = None
    me_pk = accounts.get_me_pk(conn)
    if owner and me_pk:
        names = {str(r[0]).lower() for r in conn.execute(
            "SELECT username FROM accounts WHERE pk = ? UNION SELECT username FROM username_history WHERE pk = ?",
            (me_pk, me_pk))}
        owner_matches = owner.lower() in names if names else None
    return {"id": imp["id"], "imported_at": imp["imported_at"], "filename": imp["filename"],
            "owner_username": owner, "owner_matches": owner_matches, "counts": counts, "matched": matched}


def _pending_items(conn: sqlite3.Connection, imp: sqlite3.Row) -> list[dict]:
    rows = conn.execute("""SELECT username, timestamp FROM export_relations
                           WHERE import_id = ? AND kind = 'pending_sent'""", (imp["id"],)).fetchall()
    if not rows:
        return []
    found = _accounts_by_usernames(conn, [r["username"] for r in rows])
    me_pk = accounts.get_me_pk(conn)
    following = _list_pks(conn, display_scan_id(conn, me_pk) if me_pk else None, "following")
    items = []
    for r in rows:
        acc = found.get(str(r["username"]).lower())
        accepted = acc is not None and acc["pk"] in following
        items.append({"username": r["username"], "requested_at": _iso_from_ts(r["timestamp"]),
                      "account": account_ref(acc) if acc is not None else None,
                      "status": "accepted" if accepted else "pending"})
    items.sort(key=lambda it: it["username"])
    items.sort(key=lambda it: it["requested_at"] or "", reverse=True)   # newest first, undated last
    return items


def _pending_count(conn: sqlite3.Connection) -> int | None:
    imp = _latest_import(conn)
    if imp is None:
        return None
    return sum(1 for it in _pending_items(conn, imp) if it["status"] == "pending")


# --------------------------------------------------------------------------- #
# Scans and targets
# --------------------------------------------------------------------------- #
def scan_summary(row: Mapping) -> dict:
    """ScanSummary (docs/SPEC.md §9.2) of a `scans` row."""
    summary = util.json_loads(row["summary_json"]) if "summary_json" in row.keys() else None
    if isinstance(summary, dict):
        summary = {**summary, "diff": summary.get("diff"),
                   "pending_confirmation": bool(summary.get("pending_confirmation", False))}
    else:
        summary = None
    return {
        "id": row["id"],
        "target_pk": str(row["target_pk"]),
        "status": row["status"],
        "trigger": row["trigger"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "followers_expected": row["followers_expected"],
        "following_expected": row["following_expected"],
        "followers_fetched": row["followers_fetched"],
        "following_fetched": row["following_fetched"],
        "followers_complete": bool(row["followers_complete"]),
        "following_complete": bool(row["following_complete"]),
        "forced": bool(row["forced"]),
        "suspicious": bool(row["suspicious"]),
        "is_baseline": bool(diff.is_baseline(row)),
        "prev_scan_id": row["prev_scan_id"],
        "summary": summary,
        "error_kind": row["error_kind"],
        "error": row["error"],
    }


def _target_rows(conn: sqlite3.Connection, pk: str | None = None) -> list[sqlite3.Row]:
    """Targets with their display / last / previous-baseline scan ids and unseen event count (one query)."""
    where = "WHERE t.pk = ?" if pk is not None else ""
    return conn.execute(f"""
        SELECT x.*,
               (SELECT s.id FROM scans s WHERE s.target_pk = x.pk AND s.id < x.display_id
                  AND s.status = 'complete' AND s.suspicious = 0 ORDER BY s.id DESC LIMIT 1) AS prev_id
        FROM (SELECT {_TARGET_COLS},
                     {_DISPLAY_ID_SQL} AS display_id,
                     (SELECT s.id FROM scans s WHERE s.target_pk = t.pk AND s.status <> 'running'
                      ORDER BY s.id DESC LIMIT 1) AS last_id,
                     (SELECT COUNT(*) FROM events e WHERE e.target_pk = t.pk
                      AND e.id > t.last_seen_event_id) AS new_events
              FROM targets t JOIN accounts a ON a.pk = t.pk {where}) AS x
        ORDER BY x.is_me DESC, x.added_at, x.pk""", (str(pk),) if pk is not None else ()).fetchall()


def _build_target_summary(conn: sqlite3.Connection, row: sqlite3.Row, scans: Mapping[int, sqlite3.Row]) -> dict:
    display = scans.get(row["display_id"])
    prev = scans.get(row["prev_id"])
    last = scans.get(row["last_id"])
    deltas = None
    if display is not None and prev is not None:
        now_counts, prev_counts = _counts(conn, display), _counts(conn, prev)
        deltas = {k: now_counts[k] - prev_counts[k] for k in ("followers", "following")}
    return {
        **account_ref(row),
        "is_me": bool(row["is_me"]),
        "auto_scan": bool(row["auto_scan"]),
        "added_at": row["added_at"],
        "followers_count": row["followers_count"],
        "following_count": row["following_count"],
        "media_count": row["media_count"],
        "biography": row["biography"] or "",
        "is_accessible": bool(row["is_accessible"]),
        "followed_by_viewer": _opt_bool(row["followed_by_viewer"]),
        "follows_viewer": _opt_bool(row["follows_viewer"]),
        "profile_fetched_at": row["profile_fetched_at"],
        "last_scan": scan_summary(last) if last is not None else None,
        "display_scan": scan_summary(display) if display is not None else None,
        "deltas": deltas,
        "new_events": row["new_events"],
    }


def _summaries(conn: sqlite3.Connection, rows: list[sqlite3.Row]) -> list[dict]:
    scans = _scan_rows(conn, [i for r in rows for i in (r["display_id"], r["last_id"], r["prev_id"])])
    return [_build_target_summary(conn, r, scans) for r in rows]


def target_summary(conn: sqlite3.Connection, pk: str) -> dict:
    """TargetSummary (docs/SPEC.md §9.2). NotFoundLocal for an unknown target."""
    rows = _target_rows(conn, pk)
    if not rows:
        raise NotFoundLocal(MSG_UNKNOWN_TARGET)
    return _summaries(conn, rows)[0]


def list_targets(conn: sqlite3.Connection) -> list[dict]:
    """Every target: me first, then watched profiles by date added."""
    return _summaries(conn, _target_rows(conn))


def scans_list(conn: sqlite3.Connection, target_pk: str) -> list[dict]:
    """ScanSummary of every scan of the target, newest first."""
    target = _require_target(conn, target_pk)
    return [scan_summary(r) for r in conn.execute("SELECT * FROM scans WHERE target_pk = ? ORDER BY id DESC",
                                                  (target["pk"],))]


# --------------------------------------------------------------------------- #
# Events
# --------------------------------------------------------------------------- #
def _event_dict(row: Mapping, last_seen_event_id: int) -> dict:
    return {
        "id": row["id"],
        "type": row["type"],
        "target_pk": str(row["target_pk"]),
        "scan_id": row["scan_id"],
        "prev_scan_id": row["prev_scan_id"],
        "detected_at": row["detected_at"],
        "account": account_ref(row),
        "username": row["event_username"],
        "old_username": row["old_username"],
        "reason": row["reason"],
        "is_new": row["id"] > (last_seen_event_id or 0),
    }


def _event_types(types: Iterable[str] | str | None) -> list[str]:
    """Validated event types; ScanDiff attribute names ('followers_lost') are accepted too."""
    if types is None:
        return []
    if isinstance(types, str):
        types = types.split(",")
    wanted: list[str] = []
    for raw in types:
        name = str(raw).strip()
        if not name:
            continue
        name = diff.EVENT_TYPES.get(name, name)
        if name not in diff.TYPE_TO_ATTR:
            raise UserError(f"Type d'événement inconnu : {raw}.")
        if name not in wanted:
            wanted.append(name)
    return wanted


def events(conn: sqlite3.Connection, target_pk: str, *, types: list[str] | None = None, limit: int = 100,
           before_id: int | None = None) -> dict:
    """Events of a target, newest first, paginated with `before_id`."""
    target = _require_target(conn, target_pk)
    wanted = _event_types(types)
    limit = _int(limit, 100, lo=1, hi=MAX_EVENTS_PAGE, name="limit")
    sql = _EVENT_SELECT + " WHERE e.target_pk = ?"
    params: list = [target["pk"]]
    if wanted:
        sql += f" AND e.type IN ({_marks(len(wanted))})"
        params += wanted
    if before_id is not None:
        sql += " AND e.id < ?"
        params.append(_int(before_id, 0, lo=0, name="before_id"))
    sql += " ORDER BY e.id DESC LIMIT ?"
    params.append(limit + 1)
    rows = conn.execute(sql, params).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    return {"items": [_event_dict(r, target["last_seen_event_id"]) for r in rows],
            "next_before_id": rows[-1]["id"] if more and rows else None}


def mark_seen(conn: sqlite3.Connection, target_pk: str) -> None:
    """Every current event of the target stops being "new" (last_seen_event_id = max event id)."""
    target = _require_target(conn, target_pk)
    conn.execute(
        """UPDATE targets SET last_seen_event_id = MAX(last_seen_event_id,
               COALESCE((SELECT MAX(id) FROM events WHERE target_pk = ?), 0))
           WHERE pk = ?""", (target["pk"], target["pk"]))


# --------------------------------------------------------------------------- #
# Scan detail and comparisons
# --------------------------------------------------------------------------- #
def _empty_diff_lists() -> dict:
    return {attr: [] for attr in diff.EVENT_TYPES}


def _diff_item(acc: Mapping | None, pk: str, username_then: str, old_username: str | None,
               reason: str | None) -> dict:
    ref = account_ref(acc) if acc is not None else _stub_ref(pk, username_then)
    return {**ref, "username_then": username_then, "old_username": old_username, "reason": reason}


def _diff_lists_from_events(conn: sqlite3.Connection, scan_id: int) -> dict:
    lists = _empty_diff_lists()
    for r in conn.execute(_EVENT_SELECT + " WHERE e.scan_id = ? ORDER BY e.username, e.account_pk", (int(scan_id),)):
        lists[diff.TYPE_TO_ATTR[r["type"]]].append(
            _diff_item(r, r["pk"], r["event_username"], r["old_username"], r["reason"]))
    return lists


def _diff_lists_live(conn: sqlite3.Connection, old_id: int, new_id: int) -> dict:
    d = diff.compute_diff(conn, old_id, new_id)
    entries = {attr: getattr(d, attr) for attr in diff.EVENT_TYPES}
    accs = _accounts_by_pk(conn, {e.pk for es in entries.values() for e in es})
    return {attr: [_diff_item(accs.get(e.pk), e.pk, e.username, e.old_username, None) for e in es]
            for attr, es in entries.items()}


def scan_detail(conn: sqlite3.Connection, scan_id: int) -> dict:
    """{"scan", "target", "prev", "diff"}: stored events for a baseline, a live diff for a suspicious scan."""
    row = diff.get_scan(conn, scan_id)
    target = accounts.get_account(conn, row["target_pk"])
    prev_id = row["prev_scan_id"]
    if prev_id is None and row["status"] in ("complete", "incomplete"):
        prev_id = diff.previous_baseline(conn, row["target_pk"], row["id"])
    prev = _scan_rows(conn, [prev_id]).get(prev_id) if prev_id is not None else None
    lists = None
    if row["status"] == "complete" and row["suspicious"]:
        if prev is not None:
            lists = _diff_lists_live(conn, prev["id"], row["id"])
    elif diff.is_baseline(row) and row["prev_scan_id"] is not None:
        lists = _diff_lists_from_events(conn, row["id"])
    return {
        "scan": scan_summary(row),
        "target": account_ref(target) if target is not None else _stub_ref(row["target_pk"], ""),
        "prev": scan_summary(prev) if prev is not None else None,
        "diff": lists,
    }


def compare_scans(conn: sqlite3.Connection, target_pk: str, a: int, b: int) -> dict:
    """Live diff between two scans of a target; "a" is always the older one."""
    target = _require_target(conn, target_pk)
    ra = diff.get_scan(conn, _int(a, 0, lo=0, name="a"))
    rb = diff.get_scan(conn, _int(b, 0, lo=0, name="b"))
    for r in (ra, rb):
        if r["target_pk"] != target["pk"]:
            raise NotFoundLocal("Scan introuvable pour ce profil.")
    if ra["id"] == rb["id"]:
        raise UserError("Choisis deux scans différents.")
    for r in (ra, rb):
        if r["status"] not in ("complete", "incomplete"):
            raise UserError(f"Le scan n°{r['id']} n'a pas de listes à comparer (scan échoué, annulé ou en cours).")
    if ra["id"] > rb["id"]:
        ra, rb = rb, ra
    return {"a": scan_summary(ra), "b": scan_summary(rb), "diff": _diff_lists_live(conn, ra["id"], rb["id"])}


# --------------------------------------------------------------------------- #
# Relations (lists of a scan)
# --------------------------------------------------------------------------- #
def _snapshot(conn: sqlite3.Connection, scan_id: int) -> tuple[dict[str, sqlite3.Row], dict[str, sqlite3.Row]]:
    """Both lists of a scan with account data and flags: ({pk: row} followers, {pk: row} following)."""
    followers: dict[str, sqlite3.Row] = {}
    following: dict[str, sqlite3.Row] = {}
    for r in conn.execute(f"""SELECT e.list, e.position, {_ACCOUNT_COLS}, f.whitelisted, f.handled, f.note
                              FROM scan_edges e JOIN accounts a ON a.pk = e.account_pk
                              LEFT JOIN account_flags f ON f.pk = e.account_pk
                              WHERE e.scan_id = ?""", (int(scan_id),)):
        (followers if r["list"] == "followers" else following)[r["pk"]] = r
    return followers, following


def _members(list_name: str, followers: Mapping[str, object], following: Mapping[str, object]) -> list[str]:
    if list_name == "followers":
        return list(followers)
    if list_name == "following":
        return list(following)
    if list_name == "mutuals":
        return [pk for pk in followers if pk in following]
    if list_name == "fans":
        return [pk for pk in followers if pk not in following]
    return [pk for pk in following if pk not in followers]          # not_following_back


def _sort_items(items: list[dict], sort: str) -> None:
    if sort == "alpha":
        items.sort(key=lambda it: (_fold(it["username"]), it["username"], it["pk"]))
    elif sort == "oldest":
        items.sort(key=lambda it: it["position"], reverse=True)
    elif sort == "since":
        # Exact export date when known, else first-seen date; newest first, Instagram order on ties.
        items.sort(key=lambda it: it["position"])
        items.sort(key=lambda it: it["since"] or it["first_seen_at"] or "", reverse=True)
    else:
        items.sort(key=lambda it: it["position"])


def _relation_items(conn: sqlite3.Connection, target_pk: str, list_name: str, *, scan_id: int | None = None,
                    q: str | None = None, hide_verified: bool | None = None, hide_whitelisted: bool | None = None,
                    hide_handled: bool | None = False, sort: str | None = "recent"
                    ) -> tuple[sqlite3.Row | None, list[dict], dict]:
    """(scan row, filtered and sorted items, hidden counts) shared by relations() and relations_csv()."""
    if list_name not in LISTS:
        raise UserError(f"Liste inconnue : {list_name}.")
    sort = sort or "recent"
    if sort not in SORTS:
        raise UserError(f"Tri inconnu : {sort}.")
    target = _require_target(conn, target_pk)
    if hide_verified is None:
        hide_verified = (list_name == "not_following_back"
                         and bool(db.get_setting(conn, "hide_verified_not_following_back")))
    if hide_whitelisted is None:
        hide_whitelisted = list_name == "not_following_back"
    hide_handled = bool(hide_handled)
    hidden = {"verified": 0, "whitelisted": 0, "handled": 0}

    scan = _resolve_scan(conn, target["pk"], scan_id)
    if scan is None:
        return None, [], hidden
    followers, following = _snapshot(conn, scan["id"])
    source = _SOURCE_LIST[list_name]
    rows = followers if source == "followers" else following
    members = _members(list_name, followers, following)
    term = _fold_query(q)
    if term:
        members = [pk for pk in members
                   if term in _fold(rows[pk]["username"]) or term in _fold(rows[pk]["full_name"])]

    first_seen = _first_seen(conn, target["pk"], source)
    since = (_export_dates(conn, _EXPORT_KIND[source], {pk: rows[pk]["username"] for pk in members})
             if target["is_me"] else {})
    new_types = _NEW_EVENT_TYPES[list_name]
    new = {r[0] for r in conn.execute(
        f"SELECT account_pk FROM events WHERE scan_id = ? AND type IN ({_marks(len(new_types))})",
        [scan["id"], *new_types])}

    items = []
    for pk in members:
        r = rows[pk]
        items.append({**account_ref(r), "position": r["position"], "first_seen_at": first_seen.get(pk),
                      "since": since.get(pk), **_flags_of(r), "is_new": pk in new})
    # Hidden counts: computed after the search, before any hiding filter.
    if hide_verified:
        hidden["verified"] = sum(1 for it in items if it["is_verified"])
    if hide_whitelisted:
        hidden["whitelisted"] = sum(1 for it in items if it["whitelisted"])
    if hide_handled:
        hidden["handled"] = sum(1 for it in items if it["handled"])
    items = [it for it in items
             if not (hide_verified and it["is_verified"]) and not (hide_whitelisted and it["whitelisted"])
             and not (hide_handled and it["handled"])]
    _sort_items(items, sort)
    return scan, items, hidden


def relations(conn: sqlite3.Connection, target_pk: str, list_name: str, *, scan_id: int | None = None,
              q: str | None = None, hide_verified: bool | None = None, hide_whitelisted: bool | None = None,
              hide_handled: bool = False, sort: str = "recent", offset: int = 0, limit: int = 200) -> dict:
    """One list of the display scan (or `scan_id`), filtered, sorted then paginated (docs/SPEC.md §6.2)."""
    scan, items, hidden = _relation_items(conn, target_pk, list_name, scan_id=scan_id, q=q,
                                          hide_verified=hide_verified, hide_whitelisted=hide_whitelisted,
                                          hide_handled=hide_handled, sort=sort)
    offset = _int(offset, 0, lo=0, name="offset")
    limit = _int(limit, 200, lo=1, hi=MAX_PAGE_SIZE, name="limit")
    return {"list": list_name, "scan": scan_summary(scan) if scan is not None else None, "total": len(items),
            "offset": offset, "limit": limit, "hidden": hidden, "items": items[offset:offset + limit]}


def _csv_cell(value: str) -> str:
    """Neutralise spreadsheet formulas (a full name like '=HYPERLINK(...)')."""
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def _fr_date(value: str | None) -> str:
    """JJ/MM/AAAA in the computer's local time zone ('' when unknown)."""
    dt = _dt(value)
    if dt is None:
        return ""
    try:
        dt = dt.astimezone()
    except (OverflowError, OSError, ValueError):       # dates Windows can't localise (before 1970)
        pass
    return dt.strftime("%d/%m/%Y")


def relations_csv(conn: sqlite3.Connection, target_pk: str, list_name: str, **filters) -> str:
    """Every row of a list (same filters and sort as relations(), no pagination) as ';'-separated CSV.

    No BOM: the HTTP layer prepends it when encoding the response.
    "Depuis" is the exact export date when known, else the first-seen date.
    """
    filters.pop("offset", None)
    filters.pop("limit", None)
    _, items, _ = _relation_items(conn, target_pk, list_name, **filters)
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    writer.writerow(CSV_HEADER)
    for it in items:
        writer.writerow([
            _csv_cell(it["username"]),
            _csv_cell(it["full_name"]),
            "Oui" if it["is_verified"] else "Non",
            "Oui" if it["is_private"] else "Non",
            f"https://www.instagram.com/{it['username']}/",
            _fr_date(it["since"] or it["first_seen_at"]),
        ])
    return buf.getvalue()


# --------------------------------------------------------------------------- #
# Follow / unfollow detector
# --------------------------------------------------------------------------- #
def _follow_unfollow_days(conn: sqlite3.Connection, days: int | None) -> int:
    if days is None:
        days = db.get_setting(conn, "follow_unfollow_days")
    return _int(days, 14, lo=1, hi=3650, name="days")


def _cycles(events_: Sequence[tuple[str, str]], days: int, export_since: str | None) -> list[dict]:
    """Follow -> unfollow cycles of one account: `events_` = [(type, detected_at)] in id order.

    A cycle is a follower_gained at t1 followed by a follower_lost at t2 with
    t2 - t1 <= days. When the first event is a loss (the account was already a
    follower before tracking started), the exact export follow date can stand
    in for t1 (source "export").
    """
    limit = days * 86400
    cycles: list[dict] = []
    start: tuple[str, str] | None = None            # (followed_at, source)
    for index, (etype, at) in enumerate(events_):
        if etype == "follower_gained":
            start = (at, "scans")
            continue
        if etype != "follower_lost":
            continue
        if start is None and index == 0 and export_since:
            start = (export_since, "export")
        if start is not None:
            t1, t2 = _dt(start[0]), _dt(at)
            if t1 is not None and t2 is not None:
                seconds = (t2 - t1).total_seconds()
                if 0 <= seconds <= limit:
                    cycles.append({"followed_at": start[0], "unfollowed_at": at,
                                   "duration_days": round(seconds / 86400, 1), "source": start[1]})
        start = None
    return cycles


def follow_unfollow(conn: sqlite3.Connection, target_pk: str, *, days: int | None = None) -> dict:
    """Accounts that followed the target then unfollowed it within `days` (docs/SPEC.md §6.2)."""
    target = _require_target(conn, target_pk)
    days = _follow_unfollow_days(conn, days)
    rows = conn.execute(f"""SELECT e.type, e.detected_at, {_ACCOUNT_COLS}, f.whitelisted, f.handled, f.note
                            FROM events e JOIN accounts a ON a.pk = e.account_pk
                            LEFT JOIN account_flags f ON f.pk = e.account_pk
                            WHERE e.target_pk = ? AND e.type IN ('follower_gained', 'follower_lost')
                            ORDER BY e.id""", (target["pk"],)).fetchall()
    by_pk: dict[str, list[sqlite3.Row]] = {}
    for r in rows:
        by_pk.setdefault(r["pk"], []).append(r)
    export: dict[str, str] = {}
    if target["is_me"]:
        first_is_loss = {pk: evs[0]["username"] for pk, evs in by_pk.items() if evs[0]["type"] == "follower_lost"}
        export = _export_dates(conn, "follower", first_is_loss)
    display_id = display_scan_id(conn, target["pk"])
    followers_now = _list_pks(conn, display_id, "followers")
    following_now = _list_pks(conn, display_id, "following")

    items = []
    for pk, evs in by_pk.items():
        cycles = _cycles([(r["type"], r["detected_at"]) for r in evs], days, export.get(pk))
        if not cycles:
            continue
        r = evs[-1]
        items.append({"account": {**account_ref(r), **_flags_of(r)}, "cycles": cycles,
                      "cycle_count": len(cycles), "serial": len(cycles) >= 2,
                      "follows_now": pk in followers_now, "followed_by_target": pk in following_now})
    items.sort(key=lambda it: (_fold(it["account"]["username"]), it["account"]["pk"]))
    items.sort(key=lambda it: it["cycles"][-1]["unfollowed_at"], reverse=True)   # last unfollow first
    scans_count = conn.execute("""SELECT COUNT(*) FROM scans WHERE target_pk = ? AND status = 'complete'
                                  AND suspicious = 0""", (target["pk"],)).fetchone()[0]
    return {"days": days, "items": items, "scans_count": scans_count, "note": FOLLOW_UNFOLLOW_NOTE}


# --------------------------------------------------------------------------- #
# Engagement (read directly from engagement_runs / _posts / _interactions)
# --------------------------------------------------------------------------- #
def _latest_engagement_run(conn: sqlite3.Connection, target_pk: str) -> sqlite3.Row | None:
    return conn.execute("""SELECT * FROM engagement_runs WHERE target_pk = ? AND status = 'complete'
                           ORDER BY id DESC LIMIT 1""", (str(target_pk),)).fetchone()


def _recent_followers(conn: sqlite3.Connection, target: Mapping, candidates: Mapping[str, str],
                      after: datetime) -> set[str]:
    """Followers who started following the target after `after` (docs/SPEC.md §7.1).

    "Since" = exact export date (my account), else the first scan that saw the
    account as a follower. Accounts already present in the target's very first
    snapshot followed it before tracking started: their date is unknown and
    they are never considered recent.
    """
    first_seen = _first_seen(conn, target["pk"], "followers")
    start = _dt(conn.execute("""SELECT MIN(finished_at) FROM scans WHERE target_pk = ?
                                AND status IN ('complete', 'incomplete')""", (target["pk"],)).fetchone()[0])
    since = _export_dates(conn, "follower", candidates) if target["is_me"] else {}
    recent: set[str] = set()
    for pk in candidates:
        if pk in since:
            when = _dt(since[pk])
        else:
            when = _dt(first_seen.get(pk))
            if when is not None and start is not None and when <= start:
                when = None
        if when is not None and when > after:
            recent.add(pk)
    return recent


def _ghost_count(conn: sqlite3.Connection, target: Mapping, run: Mapping) -> int | None:
    """Followers of the run's snapshot with no like/comment on the analysed posts, recent ones excluded."""
    base_id = run["base_scan_id"] or display_scan_id(conn, target["pk"])
    if base_id is None:
        return None
    # pk -> current username (export dates are matched on it first, like everywhere else)
    followers = {r[0]: r[1] for r in conn.execute(
        """SELECT e.account_pk, a.username FROM scan_edges e JOIN accounts a ON a.pk = e.account_pk
           WHERE e.scan_id = ? AND e.list = 'followers'""", (int(base_id),))}
    engaged = {r[0] for r in conn.execute("SELECT DISTINCT account_pk FROM engagement_interactions WHERE run_id = ?",
                                          (run["id"],))}
    candidates = {pk: name for pk, name in followers.items() if pk not in engaged}
    taken = [_dt(r[0]) for r in conn.execute("SELECT taken_at FROM engagement_posts WHERE run_id = ?", (run["id"],))]
    taken = [t for t in taken if t is not None]
    if not candidates or not taken:
        return len(candidates)
    return len(candidates) - len(_recent_followers(conn, target, candidates, min(taken)))


# --------------------------------------------------------------------------- #
# Overview (dashboard)
# --------------------------------------------------------------------------- #
def _suspicious_message(conn: sqlite3.Connection, row: Mapping) -> str:
    summary = util.json_loads(row["summary_json"])
    counts = summary.get("diff") if isinstance(summary, dict) else None
    if not isinstance(counts, dict):
        prev = row["prev_scan_id"] or diff.previous_baseline(conn, row["target_pk"], row["id"])
        counts = diff.compute_diff(conn, prev, row["id"]).counts() if prev else {}
    lost_followers = int(counts.get("followers_lost") or 0)
    lost_following = int(counts.get("following_removed") or 0)
    parts = []
    if lost_followers:
        parts.append(f"{_num(lost_followers)} " + ("abonné perdu" if lost_followers == 1 else "abonnés perdus"))
    if lost_following:
        parts.append(f"{_num(lost_following)} "
                     + ("abonnement en moins" if lost_following == 1 else "abonnements en moins"))
    what = " et ".join(parts) + " d'un coup" if parts else "des changements inhabituels"
    return (f"Le dernier scan montre {what}. "
            "Ça peut venir d'Instagram : confirme ces changements ou relance un scan.")


def _warnings(conn: sqlite3.Connection, target: Mapping, display: Mapping | None) -> list[dict]:
    """Dashboard warnings. Running and cancelled scans never produce one."""
    pk = target["pk"]
    warnings: list[dict] = []
    # A suspicious scan newer than the latest baseline is still waiting for confirmation.
    pending = conn.execute(
        """SELECT * FROM scans WHERE target_pk = ? AND status = 'complete' AND suspicious = 1
           AND id > COALESCE((SELECT MAX(id) FROM scans WHERE target_pk = ? AND status = 'complete'
                              AND suspicious = 0), 0)
           ORDER BY id DESC LIMIT 1""", (pk, pk)).fetchone()
    if pending is not None:
        warnings.append({"kind": "suspicious", "scan_id": pending["id"], "message": _suspicious_message(conn, pending)})
    latest = conn.execute("""SELECT * FROM scans WHERE target_pk = ? AND status IN ('complete', 'incomplete', 'failed')
                             ORDER BY id DESC LIMIT 1""", (pk,)).fetchone()
    incomplete = None
    if latest is not None and latest["status"] == "incomplete":
        incomplete = latest
    elif display is not None and display["status"] == "incomplete":
        incomplete = display              # lists come from an incomplete scan (no baseline yet)
    if incomplete is not None:
        warnings.append({"kind": "incomplete", "scan_id": incomplete["id"],
                         "message": incomplete["error"] or MSG_INCOMPLETE})
    private = not target["is_me"] and not target["is_accessible"]
    if latest is not None and latest["status"] == "failed" and not (private and latest["error_kind"] == "private"):
        warnings.append({"kind": "failed", "scan_id": latest["id"], "message": latest["error"] or MSG_FAILED})
    if private:
        warnings.append({"kind": "private", "scan_id": None,
                         "message": f"Profil privé : abonne-toi à @{target['username']} pour pouvoir suivre ses listes."})
    elif display is None and not warnings:
        warnings.append({"kind": "no_scan", "scan_id": None, "message": MSG_NO_SCAN})
    return warnings


def _last_changes(conn: sqlite3.Connection, display: Mapping | None, last_seen_event_id: int) -> dict | None:
    if display is None or not diff.is_baseline(display) or display["prev_scan_id"] is None:
        return None
    grouped: dict[str, list[dict]] = {key: [] for key in _CHANGE_KEYS.values()}
    for r in conn.execute(_EVENT_SELECT + " WHERE e.scan_id = ? ORDER BY e.username, e.account_pk",
                          (display["id"],)):
        grouped[_CHANGE_KEYS[r["type"]]].append(_event_dict(r, last_seen_event_id))
    return {"scan_id": display["id"], "prev_scan_id": display["prev_scan_id"],
            "detected_at": display["finished_at"], "events": grouped}


def overview(conn: sqlite3.Connection, target_pk: str) -> dict:
    """Dashboard of a target (docs/SPEC.md §9.5)."""
    rows = _target_rows(conn, target_pk)
    if not rows:
        raise NotFoundLocal(MSG_UNKNOWN_TARGET)
    row = rows[0]
    scans = _scan_rows(conn, (row["display_id"], row["last_id"], row["prev_id"]))
    summary = _build_target_summary(conn, row, scans)
    display = scans.get(row["display_id"])
    prev = scans.get(row["prev_id"])

    counts: dict = dict.fromkeys(COUNT_KEYS)
    display_counts = _counts(conn, display) if display is not None else None
    if display_counts is not None:
        counts.update(display_counts)
    counts["pending_requests"] = _pending_count(conn) if row["is_me"] else None
    deltas = None
    if display_counts is not None and prev is not None:
        prev_counts = _counts(conn, prev)
        deltas = {k: display_counts[k] - prev_counts[k] for k in COUNT_KEYS}

    series = [{"scan_id": r["id"], "date": r["finished_at"], "followers": r["followers_fetched"],
               "following": r["following_fetched"]}
              for r in conn.execute("""SELECT id, finished_at, followers_fetched, following_fetched FROM scans
                                       WHERE target_pk = ? AND status = 'complete' AND suspicious = 0
                                       ORDER BY id""", (row["pk"],))]
    run = _latest_engagement_run(conn, row["pk"])
    teasers = {
        "follow_unfollow": len(follow_unfollow(conn, row["pk"])["items"]),
        "ghosts": _ghost_count(conn, row, run) if run is not None else None,
        "engagement_run_at": (run["finished_at"] or run["started_at"]) if run is not None else None,
        "new_events": row["new_events"],
    }
    return {
        "target": summary,
        "scan": summary["display_scan"],
        "counts": counts,
        "deltas": deltas,
        "last_changes": _last_changes(conn, display, row["last_seen_event_id"]),
        "series": series,
        "insights": teasers,
        "warnings": _warnings(conn, row, display),
    }


# --------------------------------------------------------------------------- #
# Account card
# --------------------------------------------------------------------------- #
def _event_text(etype: str, reason: str | None, *, mine: bool, target_username: str, username: str,
                old_username: str | None) -> str:
    """French sentence of one event about an account, from the point of view of that account."""
    gone = reason == "not_found"
    if etype == "username_changed":
        return f"A changé de pseudo : @{old_username} → @{username}"
    if mine:
        if etype == "follower_gained":
            return "A commencé à te suivre"
        if etype == "follower_lost":
            return "Compte introuvable (désactivé, supprimé ou t'a bloqué)" if gone else "A arrêté de te suivre"
        if etype == "following_added":
            return "Tu as commencé à suivre ce compte"
        return "Tu ne suis plus ce compte" + (" — compte introuvable" if gone else "")
    t = f"@{target_username}"
    if etype == "follower_gained":
        return f"A commencé à suivre {t}"
    if etype == "follower_lost":
        return f"Ne suit plus {t}" + (" — compte introuvable" if gone else "")
    if etype == "following_added":
        return f"{t} a commencé à suivre ce compte"
    return f"{t} ne suit plus ce compte" + (" — compte introuvable" if gone else "")


def _timeline(acc: Mapping, export: Mapping[str, str | None], ev_rows: Sequence[Mapping],
              target_refs: Mapping[str, dict], target_is_me: Mapping[str, bool], me_ref: dict | None) -> list[dict]:
    """Every dated fact about an account, newest first (equal dates: events, then export, then first seen)."""
    entries: list[tuple[datetime, int, int, dict]] = []

    def add(date: str | None, kind: str, target: dict | None, text: str, reason: str | None = None,
            rank: int = 1, seq: int = 0) -> None:
        if date:
            entries.append((_dt(date) or _EPOCH, rank, seq,
                            {"date": date, "kind": kind, "target": target, "text": text, "reason": reason}))

    add(acc["first_seen_at"], "first_seen", None, "Vu pour la première fois", rank=0)
    add(export.get("follower"), "export_follower", me_ref, "A commencé à te suivre (date exacte, export Instagram)")
    add(export.get("following"), "export_following", me_ref, "Tu as commencé à suivre ce compte (date exacte, export Instagram)")
    add(export.get("pending_sent"), "pending_request", me_ref, "Demande d'abonnement envoyée")
    renames: set[tuple[str | None, str]] = set()
    for r in sorted(ev_rows, key=lambda e: (_dt(e["detected_at"]) or _EPOCH, e["id"])):
        if r["type"] == "username_changed":
            key = (r["old_username"], r["username"])
            if key in renames:              # the same rename seen by several targets
                continue
            renames.add(key)
            target = None
        else:
            target = target_refs.get(r["target_pk"])
        text = _event_text(r["type"], r["reason"], mine=target_is_me.get(r["target_pk"], False),
                           target_username=(target_refs.get(r["target_pk"]) or {}).get("username", "?"),
                           username=r["username"], old_username=r["old_username"])
        add(r["detected_at"], r["type"], target, text, r["reason"], rank=2, seq=r["id"])
    entries.sort(key=lambda e: (e[0], e[1], e[2]), reverse=True)        # newest first
    return [e[3] for e in entries]


def account_card(conn: sqlite3.Connection, pk: str) -> dict:
    """AccountCard (docs/SPEC.md §9.7): everything known about one account."""
    pk = str(pk)
    acc = conn.execute("SELECT * FROM accounts WHERE pk = ?", (pk,)).fetchone()
    if acc is None:
        raise NotFoundLocal(MSG_UNKNOWN_ACCOUNT)
    history = conn.execute("""SELECT username, first_seen_at, last_seen_at FROM username_history WHERE pk = ?
                              ORDER BY last_seen_at DESC, first_seen_at DESC""", (pk,)).fetchall()
    targets = conn.execute(f"""SELECT t.pk, t.is_me, {_DISPLAY_ID_SQL} AS display_id, a.username, a.full_name,
                                      a.is_private, a.is_verified, a.status
                               FROM targets t JOIN accounts a ON a.pk = t.pk
                               ORDER BY t.is_me DESC, t.added_at, t.pk""").fetchall()
    me = next((t for t in targets if t["is_me"]), None)
    target_refs = {t["pk"]: account_ref(t) for t in targets}
    target_is_me = {t["pk"]: bool(t["is_me"]) for t in targets}
    me_ref = target_refs[me["pk"]] if me is not None else None

    display_ids = [t["display_id"] for t in targets if t["display_id"] is not None]
    membership: set[tuple[int, str]] = set()
    for chunk in _chunks(display_ids):
        membership.update((r[0], r[1]) for r in conn.execute(
            f"SELECT scan_id, list FROM scan_edges WHERE account_pk = ? AND scan_id IN ({_marks(len(chunk))})",
            [pk, *chunk]))
    export = _account_export_dates(conn, [acc["username"], *(h["username"] for h in history)])
    flags = conn.execute("SELECT whitelisted, handled, note FROM account_flags WHERE pk = ?", (pk,)).fetchone()
    ev_rows = conn.execute("""SELECT id, type, target_pk, detected_at, username, old_username, reason
                              FROM events WHERE account_pk = ? ORDER BY id""", (pk,)).fetchall()

    me_block = None
    if me is not None and me["pk"] != pk:
        sid = me["display_id"]
        first = {r[0]: r[1] for r in conn.execute(
            """SELECT e.list, MIN(s.finished_at) FROM scan_edges e JOIN scans s ON s.id = e.scan_id
               WHERE e.account_pk = ? AND s.target_pk = ? AND s.finished_at IS NOT NULL GROUP BY e.list""",
            (pk, me["pk"]))}
        i_follow = (sid, "following") in membership if sid is not None else None
        me_block = {
            "follows_me": (sid, "followers") in membership if sid is not None else None,
            "i_follow": i_follow,
            "follower_since": export.get("follower"),
            "following_since": export.get("following"),
            "first_seen_follower_at": first.get("followers"),
            "first_seen_following_at": first.get("following"),
            # An accepted request is no longer pending.
            "pending_request_since": None if i_follow else export.get("pending_sent"),
        }

    in_targets = []
    for t in targets:
        sid = t["display_id"]
        if sid is None or t["pk"] == pk:
            continue
        in_followers, in_following = (sid, "followers") in membership, (sid, "following") in membership
        if in_followers or in_following:
            in_targets.append({"target": target_refs[t["pk"]], "is_me": bool(t["is_me"]),
                               "in_followers": in_followers, "in_following": in_following})

    engagement = None
    follow_unfollow_info = None
    if me is not None:
        run = _latest_engagement_run(conn, me["pk"])
        if run is not None:
            likes, comments = conn.execute(
                """SELECT COALESCE(SUM(CASE WHEN kind = 'like' THEN count END), 0),
                          COALESCE(SUM(CASE WHEN kind = 'comment' THEN count END), 0)
                   FROM engagement_interactions WHERE run_id = ? AND account_pk = ?""", (run["id"], pk)).fetchone()
            engagement = {"run_at": run["finished_at"] or run["started_at"], "posts_analyzed": run["posts_analyzed"],
                          "likes": likes, "comments": comments}
        my_events = [(r["type"], r["detected_at"]) for r in ev_rows
                     if r["target_pk"] == me["pk"] and r["type"] in _FOLLOWER_EVENTS]
        cycles = _cycles(my_events, _follow_unfollow_days(conn, None), export.get("follower"))
        if cycles:
            follow_unfollow_info = {"cycle_count": len(cycles)}

    return {
        "account": {**account_ref(acc), "first_seen_at": acc["first_seen_at"], "last_seen_at": acc["last_seen_at"],
                    "status_checked_at": acc["status_checked_at"]},
        "usernames": [{"username": h["username"], "first_seen_at": h["first_seen_at"],
                       "last_seen_at": h["last_seen_at"]} for h in history],
        "flags": _flags_of(flags) if flags is not None else {"whitelisted": False, "handled": False, "note": ""},
        "me": me_block,
        "in_targets": in_targets,
        "timeline": _timeline(acc, export, ev_rows, target_refs, target_is_me, me_ref),
        "engagement": engagement,
        "follow_unfollow": follow_unfollow_info,
    }


# --------------------------------------------------------------------------- #
# Flags, whitelist, search, pending requests
# --------------------------------------------------------------------------- #
def set_flags(conn: sqlite3.Connection, pk: str, *, whitelisted: bool | None = None, handled: bool | None = None,
              note: str | None = None) -> dict:
    """Update the user's annotations of an account (None = unchanged). Returns {"whitelisted","handled","note"}."""
    pk = str(pk)
    if accounts.get_account(conn, pk) is None:
        raise NotFoundLocal(MSG_UNKNOWN_ACCOUNT)
    if note is not None:
        note = str(note).strip()
        if len(note) > NOTE_MAX_LENGTH:
            raise UserError(f"La note est trop longue ({NOTE_MAX_LENGTH} caractères maximum).")
    row = conn.execute("SELECT * FROM account_flags WHERE pk = ?", (pk,)).fetchone()
    w, w_at = (bool(row["whitelisted"]), row["whitelisted_at"]) if row else (False, None)
    h, h_at = (bool(row["handled"]), row["handled_at"]) if row else (False, None)
    text = (row["note"] or "") if row else ""
    if whitelisted is None and handled is None and note is None:
        return {"whitelisted": w, "handled": h, "note": text}
    now = util.now_iso()
    if whitelisted is not None:
        w_at = (w_at or now) if (whitelisted and w) else (now if whitelisted else None)
        w = bool(whitelisted)
    if handled is not None:
        h_at = (h_at or now) if (handled and h) else (now if handled else None)
        h = bool(handled)
    if note is not None:
        text = note
    conn.execute(
        """INSERT INTO account_flags (pk, whitelisted, whitelisted_at, handled, handled_at, note, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(pk) DO UPDATE SET whitelisted = excluded.whitelisted,
               whitelisted_at = excluded.whitelisted_at, handled = excluded.handled,
               handled_at = excluded.handled_at, note = excluded.note, updated_at = excluded.updated_at""",
        (pk, int(w), w_at, int(h), h_at, text, now))
    return {"whitelisted": w, "handled": h, "note": text}


def whitelist(conn: sqlite3.Connection) -> list[dict]:
    """Whitelisted accounts (AccountRef + flags + whitelisted_at), alphabetical."""
    rows = conn.execute(f"""SELECT {_ACCOUNT_COLS}, f.whitelisted, f.handled, f.note, f.whitelisted_at
                            FROM account_flags f JOIN accounts a ON a.pk = f.pk
                            WHERE f.whitelisted = 1""").fetchall()
    items = [{**account_ref(r), **_flags_of(r), "whitelisted_at": r["whitelisted_at"]} for r in rows]
    items.sort(key=lambda it: (_fold(it["username"]), it["pk"]))
    return items


def _search_level(term: str, username: str, full_name: str) -> int:
    """0 = username starts with the term, 1 = full name or a word starts with it, 2 = elsewhere."""
    fu, ff = _fold(username), _fold(full_name)
    if fu.startswith(term):
        return 0
    if ff.startswith(term):
        return 1
    for text in (fu, ff):
        for m in _WORD_START.finditer(text):
            if text.startswith(term, m.end()):
                return 1
    return 2


def search(conn: sqlite3.Connection, q: str, limit: int = 20) -> list[dict]:
    """Accounts whose username or full name contains `q` (accent/case-insensitive), prefix matches first."""
    term = _fold_query(q)
    if not term:
        return []
    limit = _int(limit, 20, lo=1, hi=MAX_SEARCH_RESULTS, name="limit")
    rows = conn.execute(f"""SELECT {_ACCOUNT_COLS} FROM accounts a
                            WHERE instr(fold(a.username), ?) > 0 OR instr(fold(a.full_name), ?) > 0""",
                        (term, term)).fetchall()
    me_pk = accounts.get_me_pk(conn)
    sid = display_scan_id(conn, me_pk) if me_pk else None
    followers = _list_pks(conn, sid, "followers")
    following = _list_pks(conn, sid, "following")

    def key(r: sqlite3.Row) -> tuple:
        related = r["pk"] in followers or r["pk"] in following or r["pk"] == me_pk
        return (_search_level(term, r["username"], r["full_name"]), not related, len(r["username"]),
                r["username"], r["pk"])

    ranked = sorted(rows, key=key)[:limit]
    return [{**account_ref(r),
             "follows_me": (r["pk"] in followers) if sid is not None else None,
             "i_follow": (r["pk"] in following) if sid is not None else None} for r in ranked]


def pending_requests(conn: sqlite3.Connection) -> dict:
    """Follow requests I sent (latest export import), "accepted" when the account is in my following."""
    imp = _latest_import(conn)
    if imp is None:
        return {"import": None, "items": []}
    return {"import": _import_summary(conn, imp), "items": _pending_items(conn, imp)}
