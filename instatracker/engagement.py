"""Ghost followers and top fans (docs/SPEC.md §7.1).

``run_engagement`` reads the target's latest posts with their likers and
commenters (every Instagram call goes through ``retry.call_with_backoff``,
the database is only touched between requests; phase labels come from
jobs.PHASE_LABELS); ``engagement_report`` turns the latest complete run into
the JSON shown in "Analyses".
"""
from __future__ import annotations

import sqlite3

from . import accounts, db, diff, retry, util
from .errors import Cancelled, InstaTrackerError, NotFound, NotFoundLocal, PrivateProfile, UserError
from .models import MediaItem, Profile, UserSummary

MAX_POSTS = 50
MAX_COMMENT_PAGES = 3          # per post
TOP_FANS_LIMIT = 30
NON_FOLLOWERS_LIMIT = 20
COMMENT_WEIGHT = 2             # score = likes + 2 x comments
_EMPTY_PAGES_LIMIT = 3
_CAPTION_MAX = 300

NO_BASELINE_MESSAGE = "Lance d'abord un scan complet de ce profil."
NO_POSTS_MESSAGE = "Ce profil n'a aucune publication à analyser."


# --------------------------------------------------------------------------- #
# Job
# --------------------------------------------------------------------------- #
def run_engagement(ctx, client) -> int:
    """Analyse the latest posts of ctx.target_pk; returns the engagement run id.

    Raises UserError when the target has no baseline yet (no run is created). Any
    later exception marks the run failed / cancelled and is re-raised.
    """
    pk = str(ctx.target_pk)
    run_id, _username, is_me, wanted = _start_run(ctx, pk)
    try:
        ctx.progress(phase="profile")
        profile = _fetch_profile(ctx, client, pk, is_me)
        posts = _fetch_posts(ctx, client, pk, wanted, profile.media_count)
        if not posts:
            raise UserError(NO_POSTS_MESSAGE)
        _store_posts(run_id, posts)
        _fetch_likes(ctx, client, run_id, pk, posts)
        _fetch_comments(ctx, client, run_id, pk, posts)
        ctx.progress(phase="analysis")
        _finish_run(run_id, "complete", posts_analyzed=len(posts))
    except Cancelled as exc:
        _finish_run(run_id, "cancelled", error_kind=exc.kind, error=exc.message)
        raise
    except InstaTrackerError as exc:
        _finish_run(run_id, "failed", error_kind=exc.kind, error=exc.message)
        raise
    except Exception:
        _finish_run(run_id, "failed", error_kind="internal", error="Erreur interne pendant l'analyse.")
        raise
    return run_id


def posts_requested(params: dict | None, settings: dict) -> int:
    """ctx.params["posts"] or the engagement_posts setting (first usable non-zero value), clamped 1..MAX_POSTS."""
    for raw in ((params or {}).get("posts"), settings.get("engagement_posts")):
        try:
            value = int(raw)
        except (TypeError, ValueError):
            continue
        if value:
            return max(1, min(MAX_POSTS, value))
    return 12


def _start_run(ctx, pk: str) -> tuple[int, str, bool, int]:
    with db.connection() as conn:
        target = accounts.get_target(conn, pk)
        account = accounts.get_account(conn, pk)
        if target is None or account is None:
            raise NotFoundLocal("Ce profil n'est plus suivi dans InstaTracker.")
        base_scan = diff.latest_baseline(conn, pk)
        if base_scan is None:
            raise UserError(NO_BASELINE_MESSAGE)
        wanted = posts_requested(ctx.params, db.get_settings(conn))
        cur = conn.execute(
            """INSERT INTO engagement_runs (target_pk, job_id, status, started_at, posts_requested, base_scan_id)
               VALUES (?, ?, 'running', ?, ?, ?)""",
            (pk, ctx.job_id, util.now_iso(), wanted, base_scan),
        )
        return int(cur.lastrowid), account["username"], bool(target["is_me"]), wanted


def _finish_run(run_id: int, status: str, *, posts_analyzed: int | None = None,
                error_kind: str | None = None, error: str | None = None) -> None:
    with db.connection() as conn:
        conn.execute(
            """UPDATE engagement_runs SET status = ?, finished_at = ?, posts_analyzed = COALESCE(?, posts_analyzed),
                      error_kind = ?, error = ? WHERE id = ?""",
            (status, util.now_iso(), posts_analyzed, error_kind, error, run_id),
        )


def _fetch_profile(ctx, client, pk: str, is_me: bool) -> Profile:
    """Refresh the target by its id (one request; its username may have changed) and refuse
    an unreadable private profile."""
    ctx.check_cancelled()
    profile = retry.call_with_backoff(ctx, client.profile_by_pk, pk)
    with db.connection() as conn:
        accounts.upsert_profile(conn, profile)
    if profile.is_private and not is_me and profile.followed_by_viewer is False:
        raise PrivateProfile()          # unknown (None): Instagram refuses the posts if needed
    return profile


def _fetch_posts(ctx, client, pk: str, wanted: int, media_count: int | None) -> list[MediaItem]:
    """The `wanted` latest posts, newest first (pinned posts may come first in Instagram's order)."""
    total = wanted if media_count is None else max(0, min(wanted, media_count))
    ctx.progress(phase="posts", current=0, total=total)
    if media_count == 0:
        return []
    posts: dict[str, MediaItem] = {}
    cursor: str | None = None
    seen_cursors: set[str] = set()
    empty_pages = 0
    while len(posts) < wanted:
        ctx.check_cancelled()
        page = retry.call_with_backoff(ctx, client.medias_page, pk, cursor)
        for item in page.items:
            if item.id and item.id not in posts:
                posts[item.id] = item
        ctx.progress(current=min(len(posts), wanted))
        empty_pages = 0 if page.items else empty_pages + 1
        cursor = page.next_cursor
        if cursor is None or cursor in seen_cursors or empty_pages >= _EMPTY_PAGES_LIMIT:
            break
        seen_cursors.add(cursor)
    selected = list(posts.values())[:wanted]
    return sorted(selected, key=lambda m: m.taken_at or "", reverse=True)


def _store_posts(run_id: int, posts: list[MediaItem]) -> None:
    rows = []
    for position, m in enumerate(posts):
        caption = m.caption or ""
        if len(caption) > _CAPTION_MAX:
            caption = caption[:_CAPTION_MAX - 1].rstrip() + "…"
        rows.append((run_id, m.id, m.code or "", m.taken_at or None, m.media_type, m.thumbnail_url or "",
                     caption, m.like_count, m.comment_count, position))
    with db.connection() as conn:
        conn.executemany(
            """INSERT INTO engagement_posts (run_id, media_id, code, taken_at, media_type, thumbnail_url, caption,
                                            like_count, comment_count, position)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            rows,
        )


def _unique_users(users: list[UserSummary], exclude_pk: str) -> list[UserSummary]:
    seen: dict[str, UserSummary] = {}
    for u in users:
        pk = str(u.pk)
        if pk and pk != exclude_pk and pk not in seen:
            seen[pk] = u
    return list(seen.values())


def _fetch_likes(ctx, client, run_id: int, target_pk: str, posts: list[MediaItem]) -> None:
    ctx.progress(phase="likes", current=0, total=len(posts))
    for index, media in enumerate(posts):
        ctx.check_cancelled()
        try:
            # Tried even when the like count is hidden: the likers list often still works.
            likers = retry.call_with_backoff(ctx, client.media_likers, media.id)
        except NotFound:
            likers = []                       # post deleted since it was listed
        users = _unique_users(likers, target_pk)
        with db.connection() as conn:
            accounts.upsert_users(conn, users, util.now_iso())
            conn.executemany(
                """INSERT OR IGNORE INTO engagement_interactions (run_id, media_id, account_pk, kind, count)
                   VALUES (?, ?, ?, 'like', 1)""",
                [(run_id, media.id, str(u.pk)) for u in users],
            )
            conn.execute("UPDATE engagement_posts SET likers_fetched = ? WHERE run_id = ? AND media_id = ?",
                         (len(users), run_id, media.id))
        ctx.progress(current=index + 1)


def _comment_authors(ctx, client, media_id: str, target_pk: str) -> tuple[dict[str, int], list[UserSummary]]:
    """{author pk: number of comments} over at most MAX_COMMENT_PAGES pages (the owner's replies excluded)."""
    counts: dict[str, int] = {}
    authors: dict[str, UserSummary] = {}
    cursor: str | None = None
    seen_cursors: set[str] = set()
    for _ in range(MAX_COMMENT_PAGES):
        ctx.check_cancelled()
        try:
            page = retry.call_with_backoff(ctx, client.media_comments_page, media_id, cursor)
        except NotFound:
            break
        for author in page.authors:
            pk = str(author.pk)
            if pk and pk != target_pk:
                counts[pk] = counts.get(pk, 0) + 1
                authors.setdefault(pk, author)
        cursor = page.next_cursor
        if cursor is None or cursor in seen_cursors:
            break
        seen_cursors.add(cursor)
    return counts, list(authors.values())


def _fetch_comments(ctx, client, run_id: int, target_pk: str, posts: list[MediaItem]) -> None:
    ctx.progress(phase="comments", current=0, total=len(posts))
    for index, media in enumerate(posts):
        if media.comment_count != 0:           # unknown (None) counts are still fetched
            counts, authors = _comment_authors(ctx, client, media.id, target_pk)
            with db.connection() as conn:
                accounts.upsert_users(conn, authors, util.now_iso())
                conn.executemany(
                    """INSERT OR REPLACE INTO engagement_interactions (run_id, media_id, account_pk, kind, count)
                       VALUES (?, ?, ?, 'comment', ?)""",
                    [(run_id, media.id, pk, n) for pk, n in counts.items()],
                )
                conn.execute("UPDATE engagement_posts SET commenters_fetched = ? WHERE run_id = ? AND media_id = ?",
                             (len(counts), run_id, media.id))
        ctx.progress(current=index + 1)


# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #
def engagement_report(conn: sqlite3.Connection, target_pk: str) -> dict:
    """Report of the latest complete run of the target (SPEC §7.1), or {"run": None}."""
    target_pk = str(target_pk)
    run = conn.execute(
        "SELECT * FROM engagement_runs WHERE target_pk = ? AND status = 'complete' ORDER BY id DESC LIMIT 1",
        (target_pk,),
    ).fetchone()
    if run is None:
        return {"run": None}
    posts = conn.execute("SELECT * FROM engagement_posts WHERE run_id = ? ORDER BY position",
                         (run["id"],)).fetchall()
    scan_id = run["base_scan_id"] or _display_scan_id(conn, target_pk)     # base scan deleted since
    followers = _follower_rows(conn, scan_id) if scan_id else []
    totals = _interaction_totals(conn, run["id"])
    oldest_ts = min((t for t in (_iso_ts(p["taken_at"]) for p in posts) if t is not None), default=None)
    first_seen = _first_seen_as_follower(conn, target_pk)
    initial_ts = _iso_ts(_initial_snapshot_at(conn, target_pk))
    export_since = _export_follow_dates(conn, target_pk, scan_id, followers)

    ghosts: list[dict] = []
    recent: list[dict] = []
    fans: list[dict] = []
    follower_pks: set[str] = set()
    for row in followers:
        pk = row["pk"]
        follower_pks.add(pk)
        likes, comments = totals.get(pk, (0, 0))
        if likes or comments:
            fans.append(_scored(row, likes, comments))
            continue
        since_ts = export_since.get(pk)
        item = {**accounts.account_ref(row), "since": util.ts_to_iso(since_ts) if since_ts else None,
                "first_seen_at": first_seen.get(pk)}
        if _is_recent(since_ts, _iso_ts(first_seen.get(pk)), initial_ts, oldest_ts):
            recent.append(item)
        else:
            ghosts.append(item)

    others = _interacting_accounts(conn, run["id"])
    non_followers = [_scored(others[pk], *totals[pk]) for pk in totals
                     if pk not in follower_pks and pk != target_pk and pk in others]
    for items in (fans, non_followers):
        items.sort(key=lambda i: (-i["score"], -i["comments"], -i["likes"], i["username"], i["pk"]))
    for items in (ghosts, recent):
        items.sort(key=lambda i: (i["username"], i["pk"]))

    count = len(followers)
    return {
        "run": {"id": run["id"], "started_at": run["started_at"], "finished_at": run["finished_at"],
                "posts_requested": run["posts_requested"], "posts_analyzed": run["posts_analyzed"],
                "base_scan_id": scan_id},
        "posts": [_post_dict(p) for p in posts],
        "stats": {"followers": count, "engaged_followers": len(fans), "ghosts": len(ghosts),
                  "recent_excluded": len(recent),
                  "engagement_rate": round(len(fans) / count, 3) if count else 0.0},
        "ghosts": ghosts,
        "recent_followers": recent,
        "top_fans": fans[:TOP_FANS_LIMIT],
        "engaged_non_followers": non_followers[:NON_FOLLOWERS_LIMIT],
    }


def _iso_ts(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return util.iso_to_ts(value)
    except (ValueError, TypeError, OverflowError):
        return None


def _is_recent(since_ts: int | None, first_seen_ts: int | None, initial_ts: int | None,
               oldest_post_ts: int | None) -> bool:
    """Followed after the oldest analysed post, so they may simply not have seen the posts yet.

    The exact export date (my account) wins. Otherwise the scan history decides, but followers
    already present in the first snapshot have an unknown follow date and count as old.
    """
    if oldest_post_ts is None:
        return False
    if since_ts is not None:
        return since_ts > oldest_post_ts
    if first_seen_ts is None or (initial_ts is not None and first_seen_ts <= initial_ts):
        return False
    return first_seen_ts > oldest_post_ts


def _scored(row, likes: int, comments: int) -> dict:
    return {**accounts.account_ref(row), "likes": int(likes), "comments": int(comments),
            "score": int(likes) + COMMENT_WEIGHT * int(comments)}


def _post_dict(row) -> dict:
    code = row["code"] or ""
    return {
        "media_id": row["media_id"],
        "code": code,
        "url": f"https://www.instagram.com/p/{code}/" if code else None,
        "taken_at": row["taken_at"],
        "thumbnail_url": row["thumbnail_url"] or "",
        "caption": row["caption"] or "",
        "like_count": row["like_count"],
        "comment_count": row["comment_count"],
        "likers_fetched": row["likers_fetched"],
        "commenters_fetched": row["commenters_fetched"],
    }


def _display_scan_id(conn: sqlite3.Connection, target_pk: str) -> int | None:
    """Latest baseline, else latest incomplete scan (SPEC §3 "display scan")."""
    baseline = diff.latest_baseline(conn, target_pk)
    if baseline is not None:
        return baseline
    row = conn.execute("SELECT id FROM scans WHERE target_pk = ? AND status = 'incomplete' ORDER BY id DESC LIMIT 1",
                       (target_pk,)).fetchone()
    return row["id"] if row else None


def _follower_rows(conn: sqlite3.Connection, scan_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT a.* FROM scan_edges e JOIN accounts a ON a.pk = e.account_pk
           WHERE e.scan_id = ? AND e.list = 'followers' ORDER BY e.position""",
        (int(scan_id),),
    ).fetchall()


def _interaction_totals(conn: sqlite3.Connection, run_id: int) -> dict[str, tuple[int, int]]:
    """{pk: (posts liked, comments written)} for one run."""
    rows = conn.execute(
        """SELECT account_pk,
                  SUM(CASE WHEN kind = 'like' THEN 1 ELSE 0 END) AS likes,
                  SUM(CASE WHEN kind = 'comment' THEN count ELSE 0 END) AS comments
           FROM engagement_interactions WHERE run_id = ? GROUP BY account_pk""",
        (run_id,),
    )
    return {r["account_pk"]: (r["likes"] or 0, r["comments"] or 0) for r in rows}


def _interacting_accounts(conn: sqlite3.Connection, run_id: int) -> dict[str, sqlite3.Row]:
    rows = conn.execute(
        """SELECT * FROM accounts WHERE pk IN
           (SELECT DISTINCT account_pk FROM engagement_interactions WHERE run_id = ?)""",
        (run_id,),
    )
    return {r["pk"]: r for r in rows}


def _first_seen_as_follower(conn: sqlite3.Connection, target_pk: str) -> dict[str, str]:
    """{pk: finished_at of the first scan of the target whose followers list contains pk}."""
    rows = conn.execute(
        """SELECT e.account_pk AS pk, MIN(s.finished_at) AS first_seen
           FROM scan_edges e JOIN scans s ON s.id = e.scan_id
           WHERE s.target_pk = ? AND e.list = 'followers' AND s.finished_at IS NOT NULL
           GROUP BY e.account_pk""",
        (target_pk,),
    )
    return {r["pk"]: r["first_seen"] for r in rows}


def _initial_snapshot_at(conn: sqlite3.Connection, target_pk: str) -> str | None:
    """finished_at of the target's first scan with lists (same rule as insights' dashboard ghost count)."""
    row = conn.execute(
        """SELECT MIN(finished_at) FROM scans WHERE target_pk = ? AND status IN ('complete', 'incomplete')""",
        (target_pk,),
    ).fetchone()
    return row[0] if row else None


def _export_follow_dates(conn: sqlite3.Connection, target_pk: str, scan_id: int | None,
                         followers: list[sqlite3.Row]) -> dict[str, int]:
    """{pk: follow timestamp} from the latest official export, for my account only.

    Matched like insights.py: the current username first, else the most recent past username.
    """
    target = accounts.get_target(conn, target_pk)
    if target is None or not target["is_me"] or not followers:
        return {}
    imp = conn.execute("SELECT id FROM export_imports ORDER BY id DESC LIMIT 1").fetchone()
    if imp is None:
        return {}
    exported = {str(r["username"]).lower(): r["timestamp"] for r in conn.execute(
        "SELECT username, timestamp FROM export_relations WHERE import_id = ? AND kind = 'follower'", (imp["id"],))}
    result: dict[str, int] = {}
    undecided: set[str] = set()
    for row in followers:
        name = row["username"].lower()
        if name not in exported:
            undecided.add(row["pk"])
        elif exported[name] is not None:
            result[row["pk"]] = exported[name]
    if undecided and scan_id:
        history = conn.execute(
            """SELECT h.pk, h.username FROM username_history h
               JOIN scan_edges e ON e.account_pk = h.pk AND e.scan_id = ? AND e.list = 'followers'
               ORDER BY h.last_seen_at DESC""",
            (int(scan_id),),
        )
        for r in history:
            name = str(r["username"]).lower()
            if r["pk"] in undecided and name in exported:
                undecided.discard(r["pk"])
                if exported[name] is not None:
                    result[r["pk"]] = exported[name]
    return result
