"""Scan engine: read both lists of a target, store the snapshot, compare it with the previous baseline.

docs/SPEC.md §5.3. Database rule: never keep a transaction open across an
Instagram request or a sleep — every write below is a short ``with
db.connection()`` block, and progress is only reported outside of them.

Robustness choice: a scan whose two lists are complete stays 'running' while
it is analysed (lost-account checks can take a minute) and becomes 'complete'
in the same final transaction as its events. A crash during the analysis can
therefore never leave a baseline without its events; the stale scan is
failed by jobs.cleanup_stale and the next scan picks up the changes.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass

from . import accounts, config, db, diff, retry, util
from .diff import DiffEntry, ScanDiff
from .errors import (Cancelled, CheckpointRequired, IGError, InstaTrackerError, LoginRequired, NetworkError,
                     NotFound, NotFoundLocal, PrivateProfile, RateLimited, UnexpectedResponse)
from .models import Profile, UserSummary

log = logging.getLogger(__name__)

LIST_NAMES = ("followers", "following")
LABELS = {
    "profile": "Lecture du profil…",
    "followers": "Récupération des abonnés…",
    "following": "Récupération des abonnements…",
    "analysis": "Analyse des changements…",
    "checks": "Vérification des comptes perdus…",
}
TRIGGERS = ("manual", "scheduled", "demo")
EMPTY_PAGES_LIMIT = 3  # consecutive pages without any new account -> stop
# Instagram reshuffles the ranking of other people's lists for every page (verified 2026-11-09):
# a single pass repeats ~15 % of the accounts and skips as many. Such lists are read again (the
# union converges: 279 -> 311 -> 315 / 318 on a real account), then every account of the previous
# baseline still missing is searched in the list itself before being believed gone.
MAX_PASSES = 3
RECOVER_MAX = 80       # searches per list and per scan
REREAD_LABELS = {
    "followers": "Instagram mélange cette liste : nouvelle lecture des abonnés ({n}/{max})…",
    "following": "Instagram mélange cette liste : nouvelle lecture des abonnements ({n}/{max})…",
}
RECOVER_LABELS = {
    "followers": "Vérification des abonnés absents de la lecture…",
    "following": "Vérification des abonnements absents de la lecture…",
}
INTERNAL_ERROR = "Une erreur inattendue s'est produite pendant le scan."

# stop_reason values of ListResult
END = "end"                      # natural end of the pagination
ERROR = "error"                  # rate limit / network error that survived the backoff
REPEATED_CURSOR = "repeated_cursor"
EMPTY_PAGES = "empty_pages"
MAX_SIZE = "max_size"
SKIPPED = "skipped"              # not fetched: the previous list already stopped on an error

_NOUNS = {"followers": ("abonné", "abonnés"), "following": ("abonnement", "abonnements")}


@dataclass
class ListResult:
    users: list[UserSummary]     # deduplicated, in Instagram order
    ended: bool                  # pagination reached its natural end
    error: IGError | None = None  # error that stopped pagination early (after retries)
    stop_reason: str = END
    passes: int = 1              # full readings of the list
    shuffled: bool = False       # Instagram repeated accounts within a reading (unstable ranking)
    recovered: int = 0           # accounts found again by searching the list


# --------------------------------------------------------------------------- #
# Lists
# --------------------------------------------------------------------------- #
def list_is_complete(ended: bool, fetched: int, expected: int | None, settings: dict) -> bool:
    """Natural end of the pagination AND fetched >= expected - tolerance (docs/SPEC.md §3)."""
    if not ended:
        return False
    if expected is None:
        return True
    ratio = float(settings.get("integrity_tolerance_ratio", config.DEFAULT_SETTINGS["integrity_tolerance_ratio"]))
    minimum = int(settings.get("integrity_tolerance_min", config.DEFAULT_SETTINGS["integrity_tolerance_min"]))
    return fetched >= expected - max(minimum, math.ceil(expected * ratio))


def fetch_list(ctx, client, user_pk: str, which: str, expected: int | None) -> ListResult:
    """Read a whole followers/following list page by page (deduplicated by pk, first position kept).

    When Instagram repeats accounts within a reading (its ranking changed between pages) and the
    list is still short of its counter, the list is read again, up to MAX_PASSES, and the readings
    are merged. A stable list (own account) is read once."""
    if which not in LIST_NAMES:
        raise ValueError(f"unknown list: {which}")
    page_fn = client.followers_page if which == "followers" else client.following_page
    users: list[UserSummary] = []
    seen: set[str] = set()
    shuffled = False
    result = ListResult(users, ended=False)
    for pass_no in range(1, MAX_PASSES + 1):
        label = LABELS[which] if pass_no == 1 else REREAD_LABELS[which].format(n=pass_no, max=MAX_PASSES)
        result, repeats, added = _read_pass(ctx, page_fn, user_pk, which, expected, users, seen, label)
        shuffled = shuffled or repeats > 0
        result.passes, result.shuffled = pass_no, shuffled
        if not result.ended or expected is None or len(users) >= expected:
            break
        if repeats == 0 or (pass_no > 1 and added == 0):
            break       # stable ranking (what is missing is hidden by Instagram), or nothing new any more
    return result


def _read_pass(ctx, page_fn, user_pk: str, which: str, expected: int | None, users: list[UserSummary],
               seen: set[str], label: str) -> tuple[ListResult, int, int]:
    """One full reading; unseen accounts are appended to `users`.
    Returns (result, accounts repeated within this reading, accounts added to `users`)."""
    in_pass: set[str] = set()
    cursors: set[str] = set()
    cursor: str | None = None
    unproductive = repeats = added = 0
    ctx.progress(phase=which, label=label, current=len(users), total=expected)
    while True:
        ctx.check_cancelled()
        try:
            page = retry.call_with_backoff(ctx, page_fn, user_pk, cursor)
        except (RateLimited, NetworkError) as exc:
            return ListResult(users, ended=False, error=exc, stop_reason=ERROR), repeats, added
        fresh = 0
        truncated = False
        for u in page.users:
            pk = str(u.pk)
            if pk in in_pass:
                repeats += 1
                continue
            in_pass.add(pk)
            fresh += 1
            if pk in seen:
                continue
            if len(users) >= config.MAX_LIST_SIZE:
                truncated = True
                break
            seen.add(pk)
            users.append(u)
            added += 1
        ctx.progress(phase=which, current=len(users), total=expected)
        if truncated or (page.next_cursor is not None and len(users) >= config.MAX_LIST_SIZE):
            return ListResult(users, ended=False, stop_reason=MAX_SIZE), repeats, added
        if page.next_cursor is None:
            return ListResult(users, ended=True), repeats, added
        if page.next_cursor == cursor or page.next_cursor in cursors:
            return ListResult(users, ended=False, stop_reason=REPEATED_CURSOR), repeats, added
        unproductive = unproductive + 1 if fresh == 0 else 0
        if unproductive >= EMPTY_PAGES_LIMIT:
            return ListResult(users, ended=False, stop_reason=EMPTY_PAGES), repeats, added
        cursors.add(page.next_cursor)
        cursor = page.next_cursor


def recover_missing(ctx, client, target_pk: str, which: str, result: ListResult, expected: int | None) -> int:
    """Search, in the list itself, the accounts of the previous baseline that a shuffled reading
    missed (one request each); the ones found are appended to result.users. Returns their number."""
    if not result.shuffled or not result.ended or result.error is not None:
        return 0
    if expected is not None and len(result.users) >= expected:
        return 0
    with db.connection() as conn:
        prev = diff.latest_baseline(conn, target_pk)
        rows = [] if prev is None else conn.execute(
            """SELECT e.account_pk AS pk, COALESCE(a.username, e.username) AS username
               FROM scan_edges e LEFT JOIN accounts a ON a.pk = e.account_pk
               WHERE e.scan_id = ? AND e.list = ? ORDER BY e.position""", (prev, which)).fetchall()
    present = {str(u.pk) for u in result.users}
    candidates = [(str(r["pk"]), r["username"]) for r in rows if str(r["pk"]) not in present]
    if not candidates:
        return 0
    ctx.progress(phase=which, label=RECOVER_LABELS[which], current=len(result.users), total=expected)
    for pk, username in candidates[:RECOVER_MAX]:
        ctx.check_cancelled()
        try:
            found = retry.call_with_backoff(ctx, client.search_in_list, target_pk, which, username)
        except (RateLimited, NetworkError):
            break                    # keep what was confirmed; the rest counts as absent
        except IGError:
            continue
        match = next((u for u in found if str(u.pk) == pk), None)
        if match is not None and pk not in present:
            present.add(pk)
            result.users.append(match)
            result.recovered += 1
            ctx.progress(phase=which, current=len(result.users), total=expected)
    return result.recovered


# --------------------------------------------------------------------------- #
# Lost accounts
# --------------------------------------------------------------------------- #
def classify_lost(ctx, client, entries: list[DiffEntry], *, max_checks: int) -> dict[str, str]:
    """Why did each lost follower / removed following disappear? {pk: unfollowed|not_found|unchecked}.

    At most `max_checks` lookups (deduplicated by pk), no backoff: a rate limit
    stops the checks. A cancellation here does not cancel the scan — the
    remaining entries simply stay 'unchecked'.
    """
    unique: list[DiffEntry] = []
    seen: set[str] = set()
    for entry in entries:
        if entry.pk not in seen:
            seen.add(entry.pk)
            unique.append(entry)
    reasons = {entry.pk: "unchecked" for entry in unique}
    to_check = unique[:max(0, int(max_checks or 0))]
    if not to_check:
        return reasons
    ctx.progress(phase="analysis", label=LABELS["checks"], current=0, total=len(to_check))
    for i, entry in enumerate(to_check, start=1):
        try:
            ctx.check_cancelled()
            reasons[entry.pk] = _check_account(client, entry)
        except Cancelled:
            break
        except (RateLimited, LoginRequired, CheckpointRequired):
            break  # every further request would fail the same way: stop asking
        except IGError:
            pass   # stays 'unchecked'
        ctx.progress(current=i)
    return reasons


def _check_account(client, entry: DiffEntry) -> str:
    """One lookup by id: the id never changes, so a renamed account is still found, and it costs
    one request where a username lookup costs two (search + profile, docs/INSTAGRAM_API.md)."""
    try:
        profile: Profile = client.profile_by_pk(entry.pk)
    except NotFound:
        with db.connection() as conn:
            accounts.set_account_status(conn, entry.pk, "not_found", util.now_iso())
        return "not_found"
    if str(profile.pk) != entry.pk:
        raise UnexpectedResponse(detail="profile_by_pk returned another account")
    now = util.now_iso()
    with db.connection() as conn:
        accounts.upsert_profile(conn, profile, now)
        accounts.set_account_status(conn, entry.pk, "active", now)
    return "unfollowed"


# --------------------------------------------------------------------------- #
# Scan
# --------------------------------------------------------------------------- #
def run_scan(ctx, client) -> int:
    """Scan ctx.target_pk (docs/SPEC.md §5.3). Returns the scan id.

    Exceptions (Cancelled, IG errors, bugs) mark the scan cancelled/failed —
    without any snapshot rows — before being re-raised.
    """
    scan_id, target, username, settings = _start_scan(ctx)
    try:
        _scan(ctx, client, scan_id, target, username, settings)
    except Cancelled as exc:
        _abort_scan(scan_id, "cancelled", exc.kind, exc.message)
        raise
    except InstaTrackerError as exc:
        _abort_scan(scan_id, "failed", exc.kind, exc.message)
        if isinstance(exc, PrivateProfile):
            _set_accessible(str(target["pk"]), False)
        raise
    except BaseException:
        _abort_scan(scan_id, "failed", "internal", INTERNAL_ERROR)
        raise
    return scan_id


def _start_scan(ctx) -> tuple[int, dict, str, dict]:
    target_pk = str(ctx.target_pk)
    with db.connection() as conn:
        target = accounts.get_target(conn, target_pk)
        account = accounts.get_account(conn, target_pk)
        if target is None or account is None:
            raise NotFoundLocal("Ce profil n'est plus suivi par InstaTracker.")
        settings = db.get_settings(conn)
        trigger = ctx.trigger if ctx.trigger in TRIGGERS else "manual"
        cur = conn.execute(
            "INSERT INTO scans (target_pk, job_id, trigger, status, started_at) VALUES (?, ?, ?, 'running', ?)",
            (target_pk, ctx.job_id, trigger, util.now_iso()),
        )
        return int(cur.lastrowid), dict(target), account["username"], settings


def _scan(ctx, client, scan_id: int, target: dict, username: str, settings: dict) -> None:
    target_pk = str(target["pk"])
    ctx.progress(phase="profile", label=LABELS["profile"])
    profile = _fetch_profile(ctx, client, target_pk, username)
    with db.connection() as conn:
        accounts.upsert_profile(conn, profile, util.now_iso())
        conn.execute("UPDATE scans SET followers_expected = ?, following_expected = ? WHERE id = ?",
                     (profile.followers_count, profile.following_count, scan_id))
    unknown_access = profile.is_private and profile.followed_by_viewer is None and not target["is_me"]
    if profile.is_private and profile.followed_by_viewer is False and not target["is_me"]:
        raise PrivateProfile(f"@{profile.username} est un compte privé : tu dois y être abonné pour voir ses listes.")
    # followed_by_viewer unknown (fallback endpoint): just try the lists, Instagram refuses them if needed.

    expected = {"followers": profile.followers_count, "following": profile.following_count}
    followers = fetch_list(ctx, client, target_pk, "followers", expected["followers"])
    if followers.error is not None:
        # Instagram keeps refusing (or is unreachable) after the backoff: don't insist with the other list.
        following = ListResult([], ended=False, error=followers.error, stop_reason=SKIPPED)
    else:
        following = fetch_list(ctx, client, target_pk, "following", expected["following"])
    results = {"followers": followers, "following": following}
    for which, result in results.items():
        recover_missing(ctx, client, target_pk, which, result, expected[which])
    if unknown_access and (followers.users or following.users or followers.ended):
        _set_accessible(target_pk, True)            # the lists of this private profile are readable

    finished_at = util.now_iso()
    complete = {which: list_is_complete(r.ended, len(r.users), expected[which], settings)
                for which, r in results.items()}
    if all(complete.values()):
        _save_snapshot(scan_id, results, complete, finished_at, "running", None, None)
        _analyse_and_complete(ctx, client, scan_id, target_pk, settings, finished_at)
    else:
        error_kind, error = incomplete_reason(results, expected, settings)
        _save_snapshot(scan_id, results, complete, finished_at, "incomplete", error_kind, error)


def _fetch_profile(ctx, client, target_pk: str, username: str) -> Profile:
    """The target's profile, looked up by its id: one request, and a username change
    (even an old username now used by someone else) cannot mislead it."""
    ctx.check_cancelled()
    try:
        profile: Profile = retry.call_with_backoff(ctx, client.profile_by_pk, target_pk)
    except NotFound:
        raise NotFound(f"Le compte @{username} est introuvable : il a peut-être été désactivé, "
                       "supprimé, ou il t'a bloqué.") from None
    if str(profile.pk) != target_pk:
        raise UnexpectedResponse(detail="profile_by_pk returned another account")
    return profile


def _save_snapshot(scan_id: int, results: dict[str, ListResult], complete: dict[str, bool], finished_at: str,
                   status: str, error_kind: str | None, error: str | None) -> None:
    """ONE transaction: accounts (seen at finished_at), snapshot rows, counters, flags, status."""
    users = results["followers"].users + results["following"].users
    edges = [(scan_id, which, str(u.pk), u.username, position)
             for which in LIST_NAMES for position, u in enumerate(results[which].users)]
    with db.connection() as conn:
        accounts.upsert_users(conn, users, finished_at)
        conn.executemany(
            "INSERT INTO scan_edges (scan_id, list, account_pk, username, position) VALUES (?, ?, ?, ?, ?)", edges
        )
        conn.execute(
            """UPDATE scans SET status = ?, finished_at = ?, followers_fetched = ?, following_fetched = ?,
                                followers_complete = ?, following_complete = ?, error_kind = ?, error = ?
               WHERE id = ?""",
            (status, finished_at, len(results["followers"].users), len(results["following"].users),
             int(complete["followers"]), int(complete["following"]), error_kind, error, scan_id),
        )
        if status == "incomplete":
            diff.save_summary(conn, scan_id)


def _analyse_and_complete(ctx, client, scan_id: int, target_pk: str, settings: dict, finished_at: str) -> None:
    ctx.progress(phase="analysis", label=LABELS["analysis"])
    with db.connection() as conn:
        prev, changes, suspicious = _compare(conn, target_pk, scan_id, settings)
    reasons: dict[str, str] = {}
    if prev is not None and not suspicious:
        max_checks = int(settings.get("lost_check_max") or 0) if settings.get("lost_check_enabled") else 0
        # Network lookups: outside of any transaction.
        reasons = classify_lost(ctx, client, changes.followers_lost + changes.following_removed,
                                max_checks=max_checks)
    with db.connection() as conn:
        conn.execute("UPDATE scans SET status = 'complete' WHERE id = ?", (scan_id,))
        # Re-evaluated here: the baseline chain may have changed during the checks
        # (e.g. an older suspicious scan confirmed meanwhile).
        prev, changes, suspicious = _compare(conn, target_pk, scan_id, settings)
        if prev is not None:
            if suspicious:
                conn.execute("UPDATE scans SET suspicious = 1, prev_scan_id = ? WHERE id = ?", (prev, scan_id))
            else:
                diff.store_events(conn, target_pk, prev, scan_id, changes, detected_at=finished_at, reasons=reasons)
        diff.save_summary(conn, scan_id)


def _compare(conn, target_pk: str, scan_id: int, settings: dict) -> tuple[int | None, ScanDiff | None, bool]:
    prev = diff.previous_baseline(conn, target_pk, scan_id)
    if prev is None:
        return None, None, False
    changes = diff.compute_diff(conn, prev, scan_id)
    return prev, changes, diff.is_suspicious(conn, changes, prev, settings)


def _set_accessible(target_pk: str, accessible: bool) -> None:
    """Record whether the lists of a (private) watched profile can be read. Never for my account; never raises."""
    try:
        with db.connection() as conn:
            if accessible:
                conn.execute("""UPDATE targets SET is_accessible = 1, followed_by_viewer = COALESCE(followed_by_viewer, 1)
                                WHERE pk = ? AND is_me = 0""", (target_pk,))
            else:
                conn.execute("UPDATE targets SET is_accessible = 0 WHERE pk = ? AND is_me = 0", (target_pk,))
    except Exception:
        log.exception("Could not update the accessibility of target %s", target_pk)


def _abort_scan(scan_id: int, status: str, error_kind: str, error: str) -> None:
    """Mark a scan that stopped on an exception (no snapshot kept). Never raises."""
    try:
        with db.connection() as conn:
            row = conn.execute("SELECT status FROM scans WHERE id = ?", (scan_id,)).fetchone()
            if row is None or row["status"] != "running":
                return
            conn.execute("DELETE FROM events WHERE scan_id = ?", (scan_id,))
            conn.execute("DELETE FROM scan_edges WHERE scan_id = ?", (scan_id,))
            conn.execute(
                """UPDATE scans SET status = ?, error_kind = ?, error = ?, finished_at = COALESCE(finished_at, ?),
                                    suspicious = 0, prev_scan_id = NULL, summary_json = NULL
                   WHERE id = ?""",
                (status, error_kind, error, util.now_iso(), scan_id),
            )
    except Exception:
        log.exception("Impossible de marquer le scan %s comme %s", scan_id, status)


# --------------------------------------------------------------------------- #
# French explanations for incomplete scans
# --------------------------------------------------------------------------- #
def _fmt(n: int) -> str:
    return f"{int(n):,}".replace(",", " ")


def _count(n: int, which: str) -> str:
    singular, plural = _NOUNS[which]
    return f"{_fmt(n)} {singular if n <= 1 else plural}"


def _list_problem(which: str, result: ListResult, expected: int | None, settings: dict) -> str | None:
    singular, plural = _NOUNS[which]
    fetched = len(result.users)
    out_of = f" sur {_fmt(expected)}" if expected is not None else ""
    stopped = f"lecture des {plural} arrêtée à {_fmt(fetched)}{out_of}."
    if result.stop_reason == SKIPPED:
        return f"Les {plural} n'ont pas été lus."
    if result.error is not None:
        if isinstance(result.error, RateLimited):
            return f"Instagram demande de ralentir : {stopped}"
        return f"Connexion à Instagram perdue : {stopped}"
    if result.stop_reason == MAX_SIZE:
        return f"Liste des {plural} trop longue : InstaTracker s'arrête à {_fmt(config.MAX_LIST_SIZE)} comptes."
    if result.stop_reason == REPEATED_CURSOR:
        return f"La pagination d'Instagram tourne en rond : {stopped}"
    if result.stop_reason == EMPTY_PAGES:
        return f"Instagram a renvoyé des pages vides : {stopped}"
    if list_is_complete(result.ended, fetched, expected, settings):
        return None
    if fetched == 0:
        return f"Instagram n'a renvoyé aucun {singular}{out_of}."
    after = f", même après {result.passes} lectures" if result.passes > 1 else ""
    return f"Instagram n'a renvoyé que {_count(fetched, which)}{out_of}{after}."


def incomplete_reason(results: dict[str, ListResult], expected: dict[str, int | None],
                      settings: dict) -> tuple[str, str]:
    """(error_kind, French explanation) of an incomplete scan."""
    problems = [p for which in LIST_NAMES
                if (p := _list_problem(which, results[which], expected[which], settings))]
    errors = [results[which].error for which in LIST_NAMES if results[which].error is not None]
    if any(isinstance(e, RateLimited) for e in errors):
        problems.append("Réessaie dans quelques heures.")
    elif errors:
        problems.append("Vérifie ta connexion internet puis relance le scan.")
    error_kind = errors[0].kind if errors else "incomplete"
    return error_kind, " ".join(problems) or "Scan incomplet."
