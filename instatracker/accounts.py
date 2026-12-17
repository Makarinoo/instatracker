"""Accounts and targets: shared write helpers and the canonical AccountRef JSON shape."""
from __future__ import annotations

import sqlite3
from typing import Iterable, Mapping

from . import util
from .models import Profile, UserSummary


def avatar_url(pk: str) -> str:
    return f"/api/avatar/{pk}"


def account_ref(row: Mapping) -> dict:
    """AccountRef — the JSON shape used for every account in API responses."""
    keys = row.keys()
    return {
        "pk": str(row["pk"]),
        "username": row["username"],
        "full_name": row["full_name"] or "",
        "is_private": bool(row["is_private"]),
        "is_verified": bool(row["is_verified"]),
        "avatar": avatar_url(str(row["pk"])),
        "status": row["status"] if "status" in keys else "active",
    }


def _flag(value: bool | None) -> int | None:
    return None if value is None else int(bool(value))


# --------------------------------------------------------------------------- #
# Accounts
# --------------------------------------------------------------------------- #
def upsert_users(conn: sqlite3.Connection, users: Iterable[UserSummary], seen_at: str | None = None) -> None:
    """Insert or refresh accounts and keep username_history up to date.

    Data older than what is stored (seen_at < last_seen_at) never overwrites newer data.
    An empty profile_pic_url never erases a known one. Seeing an account marks it 'active'.
    """
    seen_at = seen_at or util.now_iso()
    rows = []
    seen: set[str] = set()
    for u in users:
        if u.pk in seen:
            continue
        seen.add(u.pk)
        rows.append((str(u.pk), u.username, u.full_name or "", int(bool(u.is_private)),
                     int(bool(u.is_verified)), u.profile_pic_url or "", seen_at, seen_at))
    if not rows:
        return
    conn.executemany(
        """
        INSERT INTO accounts (pk, username, full_name, is_private, is_verified, profile_pic_url,
                              first_seen_at, last_seen_at, status)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active')
        ON CONFLICT(pk) DO UPDATE SET
            username        = CASE WHEN excluded.last_seen_at >= accounts.last_seen_at
                                   THEN excluded.username ELSE accounts.username END,
            full_name       = CASE WHEN excluded.last_seen_at >= accounts.last_seen_at
                                   THEN excluded.full_name ELSE accounts.full_name END,
            is_private      = CASE WHEN excluded.last_seen_at >= accounts.last_seen_at
                                   THEN excluded.is_private ELSE accounts.is_private END,
            is_verified     = CASE WHEN excluded.last_seen_at >= accounts.last_seen_at
                                   THEN excluded.is_verified ELSE accounts.is_verified END,
            profile_pic_url = CASE WHEN excluded.profile_pic_url <> ''
                                        AND excluded.last_seen_at >= accounts.last_seen_at
                                   THEN excluded.profile_pic_url ELSE accounts.profile_pic_url END,
            status          = CASE WHEN excluded.last_seen_at >= accounts.last_seen_at
                                   THEN 'active' ELSE accounts.status END,
            first_seen_at   = MIN(accounts.first_seen_at, excluded.first_seen_at),
            last_seen_at    = MAX(accounts.last_seen_at, excluded.last_seen_at)
        """,
        rows,
    )
    conn.executemany(
        """
        INSERT INTO username_history (pk, username, first_seen_at, last_seen_at) VALUES (?, ?, ?, ?)
        ON CONFLICT(pk, username) DO UPDATE SET
            first_seen_at = MIN(username_history.first_seen_at, excluded.first_seen_at),
            last_seen_at  = MAX(username_history.last_seen_at, excluded.last_seen_at)
        """,
        [(r[0], r[1], seen_at, seen_at) for r in rows],
    )


def upsert_profile(conn: sqlite3.Connection, profile: Profile, seen_at: str | None = None) -> None:
    """Store a full profile: the account row, plus the target counters if it is a target."""
    seen_at = seen_at or util.now_iso()
    upsert_users(conn, [profile.summary()], seen_at)
    update_target_from_profile(conn, profile, seen_at)


def get_account(conn: sqlite3.Connection, pk: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM accounts WHERE pk = ?", (str(pk),)).fetchone()


def find_account_by_username(conn: sqlite3.Connection, username: str) -> sqlite3.Row | None:
    """Current username first, then any past username."""
    name = util.normalize_username(username)
    row = conn.execute(
        "SELECT * FROM accounts WHERE username = ? ORDER BY last_seen_at DESC LIMIT 1", (name,)
    ).fetchone()
    if row is not None:
        return row
    return conn.execute(
        """SELECT a.* FROM username_history h JOIN accounts a ON a.pk = h.pk
           WHERE h.username = ? ORDER BY h.last_seen_at DESC LIMIT 1""",
        (name,),
    ).fetchone()


def set_account_status(conn: sqlite3.Connection, pk: str, status: str, checked_at: str | None = None) -> None:
    """status: 'active' | 'not_found'."""
    conn.execute(
        "UPDATE accounts SET status = ?, status_checked_at = ? WHERE pk = ?",
        (status, checked_at or util.now_iso(), str(pk)),
    )


# --------------------------------------------------------------------------- #
# Targets
# --------------------------------------------------------------------------- #
def get_me_pk(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("SELECT pk FROM targets WHERE is_me = 1").fetchone()
    return row["pk"] if row else None


def get_target(conn: sqlite3.Connection, pk: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM targets WHERE pk = ?", (str(pk),)).fetchone()


def ensure_target(conn: sqlite3.Connection, pk: str, *, is_me: bool = False,
                  auto_scan: bool | None = None) -> None:
    """Create the target if needed (the account row must already exist)."""
    pk = str(pk)
    conn.execute(
        """INSERT INTO targets (pk, is_me, added_at, auto_scan) VALUES (?, 0, ?, ?)
           ON CONFLICT(pk) DO UPDATE SET auto_scan = COALESCE(?, targets.auto_scan)""",
        (pk, util.now_iso(), int(bool(auto_scan)), _flag(auto_scan)),
    )
    if is_me:
        set_me(conn, pk)


def set_me(conn: sqlite3.Connection, pk: str) -> None:
    """Make `pk` the connected account. A previous "me" stays as a regular watched target."""
    pk = str(pk)
    conn.execute("UPDATE targets SET is_me = 0 WHERE is_me = 1 AND pk <> ?", (pk,))
    conn.execute("UPDATE targets SET is_me = 1, auto_scan = 1, is_accessible = 1 WHERE pk = ?", (pk,))


def update_target_from_profile(conn: sqlite3.Connection, profile: Profile, fetched_at: str | None = None) -> None:
    """Refresh a target's counters and relationship flags (no-op if not a target).

    A relationship flag Instagram did not report (None: e.g. a fallback endpoint without
    them) never erases a known one; a private profile then keeps the accessibility its
    last scan established (the scanner updates it when the lists turn out readable or not).
    """
    row = get_target(conn, profile.pk)
    if row is None:
        return
    if row["is_me"] or not profile.is_private:
        accessible = True
    elif profile.followed_by_viewer is None:
        accessible = bool(row["is_accessible"])
    else:
        accessible = bool(profile.followed_by_viewer)
    conn.execute(
        """UPDATE targets SET followers_count = ?, following_count = ?, media_count = ?, biography = ?,
                  followed_by_viewer = COALESCE(?, followed_by_viewer), follows_viewer = COALESCE(?, follows_viewer),
                  is_accessible = ?, profile_fetched_at = ?
           WHERE pk = ?""",
        (profile.followers_count, profile.following_count, profile.media_count, profile.biography or "",
         _flag(profile.followed_by_viewer), _flag(profile.follows_viewer), int(accessible),
         fetched_at or util.now_iso(), str(profile.pk)),
    )
