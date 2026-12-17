"""Snapshot comparison: diffs between scans, events, summaries and baseline-chain upkeep.

Vocabulary (docs/SPEC.md §3): a *baseline* is a scan with status 'complete'
and suspicious = 0. Events are only stored between two consecutive baselines
of the same target.
"""
from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass, field

from . import db, util
from .errors import Conflict, NotFoundLocal

# ScanDiff attribute -> events.type
EVENT_TYPES: dict[str, str] = {
    "followers_gained": "follower_gained",
    "followers_lost": "follower_lost",
    "following_added": "following_added",
    "following_removed": "following_removed",
    "username_changes": "username_changed",
}
TYPE_TO_ATTR = {v: k for k, v in EVENT_TYPES.items()}
LOSS_TYPES = ("follower_lost", "following_removed")


@dataclass(frozen=True)
class DiffEntry:
    pk: str
    username: str                     # newer username (older one for lost/removed entries)
    old_username: str | None = None   # username_changes only


@dataclass
class ScanDiff:
    followers_gained: list[DiffEntry] = field(default_factory=list)
    followers_lost: list[DiffEntry] = field(default_factory=list)
    following_added: list[DiffEntry] = field(default_factory=list)
    following_removed: list[DiffEntry] = field(default_factory=list)
    username_changes: list[DiffEntry] = field(default_factory=list)

    def counts(self) -> dict:
        return {attr: len(getattr(self, attr)) for attr in EVENT_TYPES}

    def is_empty(self) -> bool:
        return not any(self.counts().values())


# --------------------------------------------------------------------------- #
# Scan lookups
# --------------------------------------------------------------------------- #
def get_scan(conn: sqlite3.Connection, scan_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM scans WHERE id = ?", (int(scan_id),)).fetchone()
    if row is None:
        raise NotFoundLocal("Scan introuvable.")
    return row


def is_baseline(scan_row) -> bool:
    return scan_row["status"] == "complete" and not scan_row["suspicious"]


def previous_baseline(conn: sqlite3.Connection, target_pk: str, before_scan_id: int) -> int | None:
    row = conn.execute(
        """SELECT id FROM scans WHERE target_pk = ? AND id < ? AND status = 'complete' AND suspicious = 0
           ORDER BY id DESC LIMIT 1""",
        (str(target_pk), int(before_scan_id)),
    ).fetchone()
    return row["id"] if row else None


def latest_baseline(conn: sqlite3.Connection, target_pk: str) -> int | None:
    row = conn.execute(
        """SELECT id FROM scans WHERE target_pk = ? AND status = 'complete' AND suspicious = 0
           ORDER BY id DESC LIMIT 1""",
        (str(target_pk),),
    ).fetchone()
    return row["id"] if row else None


def has_newer_baseline(conn: sqlite3.Connection, target_pk: str, scan_id: int) -> bool:
    row = conn.execute(
        """SELECT 1 FROM scans WHERE target_pk = ? AND id > ? AND status = 'complete' AND suspicious = 0
           LIMIT 1""",
        (str(target_pk), int(scan_id)),
    ).fetchone()
    return row is not None


def has_active_job(conn: sqlite3.Connection, target_pk: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM jobs WHERE target_pk = ? AND status IN ('queued', 'running') LIMIT 1",
        (str(target_pk),),
    ).fetchone()
    return row is not None


def scan_edges(conn: sqlite3.Connection, scan_id: int) -> dict[str, dict[str, str]]:
    """{'followers': {pk: username}, 'following': {pk: username}} for one scan."""
    result: dict[str, dict[str, str]] = {"followers": {}, "following": {}}
    for r in conn.execute("SELECT list, account_pk, username FROM scan_edges WHERE scan_id = ?", (int(scan_id),)):
        result[r["list"]][r["account_pk"]] = r["username"]
    return result


# --------------------------------------------------------------------------- #
# Diff
# --------------------------------------------------------------------------- #
def _entries(names: dict[str, str], pks) -> list[DiffEntry]:
    return sorted((DiffEntry(pk, names[pk]) for pk in pks), key=lambda e: (e.username, e.pk))


def compute_diff(conn: sqlite3.Connection, old_scan_id: int, new_scan_id: int) -> ScanDiff:
    """Pure set comparison of two snapshots (old -> new)."""
    old = scan_edges(conn, old_scan_id)
    new = scan_edges(conn, new_scan_id)
    diff = ScanDiff(
        followers_gained=_entries(new["followers"], new["followers"].keys() - old["followers"].keys()),
        followers_lost=_entries(old["followers"], old["followers"].keys() - new["followers"].keys()),
        following_added=_entries(new["following"], new["following"].keys() - old["following"].keys()),
        following_removed=_entries(old["following"], old["following"].keys() - new["following"].keys()),
    )
    # Username per pk in each scan; the followers entry wins over the following one.
    old_names = {**old["following"], **old["followers"]}
    new_names = {**new["following"], **new["followers"]}
    changes = [DiffEntry(pk, new_names[pk], old_names[pk])
               for pk in old_names.keys() & new_names.keys() if old_names[pk] != new_names[pk]]
    diff.username_changes = sorted(changes, key=lambda e: (e.username, e.pk))
    return diff


def is_suspicious(conn: sqlite3.Connection, diff: ScanDiff, old_scan_id: int, settings: dict) -> bool:
    """True when either list lost more than max(min, ratio x previous size) accounts."""
    sizes = {"followers": 0, "following": 0}
    for r in conn.execute("SELECT list, COUNT(*) AS n FROM scan_edges WHERE scan_id = ? GROUP BY list",
                          (int(old_scan_id),)):
        sizes[r["list"]] = r["n"]
    ratio = float(settings.get("suspicious_loss_ratio", 0.2))
    minimum = int(settings.get("suspicious_loss_min", 10))
    for lost, lst in ((len(diff.followers_lost), "followers"), (len(diff.following_removed), "following")):
        if lost > max(minimum, math.ceil(ratio * sizes[lst])):
            return True
    return False


def store_events(conn: sqlite3.Connection, target_pk: str, prev_scan_id: int, scan_id: int, diff: ScanDiff, *,
                 detected_at: str, reasons: dict[str, str] | None = None) -> int:
    """Insert the events of `diff` and link scan_id to its previous baseline. Returns the number of events."""
    reasons = reasons or {}
    rows = []
    for attr, etype in EVENT_TYPES.items():
        for e in getattr(diff, attr):
            reason = reasons.get(e.pk, "unchecked") if etype in LOSS_TYPES else None
            old = e.old_username if etype == "username_changed" else None
            rows.append((str(target_pk), int(scan_id), int(prev_scan_id), etype, e.pk, e.username, old, reason,
                         detected_at))
    conn.executemany(
        """INSERT INTO events (target_pk, scan_id, prev_scan_id, type, account_pk, username, old_username, reason,
                               detected_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        rows,
    )
    conn.execute("UPDATE scans SET prev_scan_id = ? WHERE id = ?", (int(prev_scan_id), int(scan_id)))
    return len(rows)


# --------------------------------------------------------------------------- #
# Summaries
# --------------------------------------------------------------------------- #
def snapshot_counts(conn: sqlite3.Connection, scan_id: int) -> dict:
    edges = scan_edges(conn, scan_id)
    followers = set(edges["followers"])
    following = set(edges["following"])
    return {
        "followers": len(followers),
        "following": len(following),
        "mutuals": len(followers & following),
        "not_following_back": len(following - followers),
        "fans": len(followers - following),
    }


def build_summary(conn: sqlite3.Connection, scan_id: int) -> dict:
    """Summary JSON stored in scans.summary_json (docs/SPEC.md §9.2 "Summary")."""
    row = get_scan(conn, scan_id)
    summary = snapshot_counts(conn, scan_id)
    summary["diff"] = None
    summary["pending_confirmation"] = False
    if row["status"] != "complete":
        return summary
    if row["suspicious"]:
        prev = row["prev_scan_id"] or previous_baseline(conn, row["target_pk"], scan_id)
        if prev:
            summary["diff"] = compute_diff(conn, prev, scan_id).counts()
            summary["pending_confirmation"] = True
        return summary
    if row["prev_scan_id"] is not None:
        counts = {attr: 0 for attr in EVENT_TYPES}
        for r in conn.execute("SELECT type, COUNT(*) AS n FROM events WHERE scan_id = ? GROUP BY type",
                              (int(scan_id),)):
            counts[TYPE_TO_ATTR[r["type"]]] = r["n"]
        summary["diff"] = counts
    return summary


def save_summary(conn: sqlite3.Connection, scan_id: int) -> dict:
    summary = build_summary(conn, scan_id)
    conn.execute("UPDATE scans SET summary_json = ? WHERE id = ?", (util.json_dumps(summary), int(scan_id)))
    return summary


def _refresh_newer_suspicious(conn: sqlite3.Connection, target_pk: str, scan_id: int) -> None:
    """Suspicious scans after `scan_id` now compare against a different baseline: refresh them."""
    for r in conn.execute(
        "SELECT id FROM scans WHERE target_pk = ? AND id > ? AND status = 'complete' AND suspicious = 1",
        (str(target_pk), int(scan_id)),
    ).fetchall():
        prev = previous_baseline(conn, target_pk, r["id"])
        conn.execute("UPDATE scans SET prev_scan_id = ? WHERE id = ?", (prev, r["id"]))
        save_summary(conn, r["id"])


# --------------------------------------------------------------------------- #
# User actions on scans
# --------------------------------------------------------------------------- #
def confirm_suspicious(conn: sqlite3.Connection, scan_id: int) -> None:
    """The user confirms an abnormal diff: the scan becomes a baseline and its events are stored."""
    row = get_scan(conn, scan_id)
    if not (row["status"] == "complete" and row["suspicious"]):
        raise Conflict("Ce scan n'est pas en attente de confirmation.")
    target = row["target_pk"]
    if has_newer_baseline(conn, target, scan_id):
        raise Conflict("Un scan plus récent existe déjà : ce scan ne peut plus être confirmé.")
    prev = previous_baseline(conn, target, scan_id)
    conn.execute("UPDATE scans SET suspicious = 0 WHERE id = ?", (int(scan_id),))
    if prev is not None:
        store_events(conn, target, prev, scan_id, compute_diff(conn, prev, scan_id),
                     detected_at=row["finished_at"] or util.now_iso())
    save_summary(conn, scan_id)
    _refresh_newer_suspicious(conn, target, scan_id)


def force_complete(conn: sqlite3.Connection, scan_id: int, settings: dict) -> None:
    """The user accepts an incomplete scan as a baseline."""
    row = get_scan(conn, scan_id)
    if row["status"] != "incomplete":
        raise Conflict("Seul un scan incomplet peut être validé.")
    target = row["target_pk"]
    if has_newer_baseline(conn, target, scan_id):
        raise Conflict("Un scan plus récent existe déjà : ce scan ne peut plus être validé.")
    conn.execute("UPDATE scans SET status = 'complete', forced = 1 WHERE id = ?", (int(scan_id),))
    prev = previous_baseline(conn, target, scan_id)
    if prev is not None:
        d = compute_diff(conn, prev, scan_id)
        if is_suspicious(conn, d, prev, settings):
            conn.execute("UPDATE scans SET suspicious = 1, prev_scan_id = ? WHERE id = ?", (prev, int(scan_id)))
        else:
            store_events(conn, target, prev, scan_id, d, detected_at=row["finished_at"] or util.now_iso())
    save_summary(conn, scan_id)
    _refresh_newer_suspicious(conn, target, scan_id)


def delete_scan(conn: sqlite3.Connection, scan_id: int) -> None:
    """Delete a scan and keep the event chain of its target consistent."""
    row = get_scan(conn, scan_id)
    target = row["target_pk"]
    if has_active_job(conn, target):
        raise Conflict("Un scan est en cours pour ce profil : réessaie quand il sera terminé.")

    dependents = [r["id"] for r in conn.execute(
        "SELECT id FROM scans WHERE prev_scan_id = ? AND id <> ? ORDER BY id", (int(scan_id), int(scan_id))
    ).fetchall()]

    # Remember already-verified reasons so that recomputed events keep them.
    old_reasons: dict[tuple[str, str], str] = {}
    for sid in [*dependents, int(scan_id)]:
        for e in conn.execute("SELECT account_pk, type, reason FROM events WHERE scan_id = ?", (sid,)):
            if e["reason"] and e["reason"] != "unchecked":
                old_reasons.setdefault((e["account_pk"], e["type"]), e["reason"])

    if dependents:
        marks = ",".join("?" * len(dependents))
        conn.execute(f"DELETE FROM events WHERE scan_id IN ({marks})", dependents)
    conn.execute("DELETE FROM scans WHERE id = ?", (int(scan_id),))

    settings = db.get_settings(conn)
    for dep_id in dependents:
        dep = get_scan(conn, dep_id)
        prev = previous_baseline(conn, target, dep_id)
        if dep["status"] != "complete" or dep["suspicious"] or prev is None:
            conn.execute("UPDATE scans SET prev_scan_id = ? WHERE id = ?", (prev, dep_id))
            save_summary(conn, dep_id)
            continue
        d = compute_diff(conn, prev, dep_id)
        if is_suspicious(conn, d, prev, settings):
            conn.execute("UPDATE scans SET suspicious = 1, prev_scan_id = ? WHERE id = ?", (prev, dep_id))
        else:
            reasons: dict[str, str] = {}
            for e in d.followers_lost:
                if (e.pk, "follower_lost") in old_reasons:
                    reasons[e.pk] = old_reasons[(e.pk, "follower_lost")]
            for e in d.following_removed:
                if (e.pk, "following_removed") in old_reasons:
                    reasons.setdefault(e.pk, old_reasons[(e.pk, "following_removed")])
            store_events(conn, target, prev, dep_id, d, detected_at=dep["finished_at"] or util.now_iso(),
                         reasons=reasons)
        save_summary(conn, dep_id)
    _refresh_newer_suspicious(conn, target, 0)
