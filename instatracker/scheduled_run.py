"""Daily automatic scan, started by the Windows Task Scheduler.

    <root>\\.venv\\Scripts\\pythonw.exe -m instatracker.scheduled_run

Scans my account (plus the watched profiles marked "Scan auto") while holding
the WorkerLock, then shows a Windows notification summarising what changed.
The logic lives in :func:`run_scheduled` (dependencies injectable for tests),
the message in the pure :func:`build_notification_lines`; :func:`main` only
sets up logging (data/logs/scheduled.log) and returns an exit code.
Runs under pythonw.exe: no console, so nothing is ever printed.
"""
from __future__ import annotations

import logging
import logging.handlers
import sqlite3
import sys
from typing import Any, Callable

from . import accounts, config, db, diff, jobs, session_store
from .locks import WorkerLock

# Fixed name: under ``python -m`` __name__ is "__main__", outside the "instatracker" logger tree.
log = logging.getLogger("instatracker.scheduled_run")

TITLE = "InstaTracker"
HISTORY_PATH = "/#/historique"
LOCK_TIMEOUT = 60 * 60.0  # the server may be running a manual scan: wait up to 1 h
NO_SESSION_MESSAGE = "Connecte-toi à InstaTracker pour activer les scans automatiques."
NOTHING_NEW_MESSAGE = "Scan terminé : aucun changement depuis le dernier scan."
SESSION_EXPIRED_LINE = "Session Instagram expirée — reconnecte-toi."
CHECKPOINT_LINE = "Instagram demande une vérification de sécurité — ouvre InstaTracker."
MAX_LINES = 3
MAX_LINE_LENGTH = 100
MINUS = "−"  # real minus sign
SESSION_ERROR_KINDS = ("login_required", "checkpoint", "no_session")
# After one of these, scanning the next profiles would fail the same way (or upset Instagram);
# "cancelled": the user stopped the scheduled scan from the app.
STOP_ERROR_KINDS = (*SESSION_ERROR_KINDS, "rate_limited", "cancelled")
_ME_KEYS = ("follower_gained", "follower_lost")
_WATCHED_KEYS = ("follower_gained", "follower_lost", "following_added", "following_removed")

NotifyFn = Callable[..., bool]
ClientFactory = Callable[[Any, Any], Any]


# --------------------------------------------------------------------------- #
# Run
# --------------------------------------------------------------------------- #
def run_scheduled(*, notify_fn: NotifyFn | None = None, client_factory: ClientFactory | None = None,
                  session_loader: Callable[[], session_store.Session | None] | None = None,
                  lock_timeout: float = LOCK_TIMEOUT) -> dict:
    """Scan me (+ auto-scan watched profiles) then notify. Returns
    {"exit_code", "status", "results": [TargetResult], "lines", "notified", "stale_cleaned"}.

    status: ok | disabled (schedule turned off in the settings: the task should not
    exist, do nothing) | lock_timeout | no_session | demo_session.
    """
    notify_fn = notify_fn or _default_notify
    session_loader = session_loader or session_store.load
    outcome: dict = {"exit_code": 0, "status": "ok", "results": [], "lines": [], "notified": False,
                     "stale_cleaned": 0}
    with db.connection() as conn:
        if not db.get_setting(conn, "schedule_enabled"):
            log.info("Scan automatique désactivé dans les paramètres : rien à faire.")
            outcome["status"] = "disabled"
            return outcome

    lock = WorkerLock()
    if not lock.acquire(blocking=True, timeout=lock_timeout):
        log.warning("Un autre scan est toujours en cours après %s s : abandon.", int(lock_timeout))
        outcome.update(exit_code=1, status="lock_timeout")
        return outcome
    try:
        with db.connection() as conn:
            outcome["stale_cleaned"] = jobs.cleanup_stale(conn)
            settings = db.get_settings(conn)
            targets = scheduled_targets(conn, settings)

        session = session_loader()
        if session is None:
            outcome.update(exit_code=1, status="no_session", lines=[NO_SESSION_MESSAGE])
            outcome["notified"] = _send(notify_fn, [NO_SESSION_MESSAGE])
            return outcome
        if session.demo and client_factory is None:
            log.warning("Session de démonstration : pas de scan automatique sur le vrai Instagram.")
            outcome.update(exit_code=1, status="demo_session")
            return outcome

        results: list[dict] = outcome["results"]
        for target in targets:
            result = _scan_target(target, client_factory, session_loader)
            results.append(result)
            if result["error_kind"] in STOP_ERROR_KINDS:
                log.info("Arrêt après @%s (%s) : les profils suivants ne sont pas scannés.",
                         result["username"], result["error_kind"])
                break

        lines = build_notification_lines(results)
        outcome["lines"] = lines
        wanted = has_changes(results) or has_problems(results) or not settings.get("notify_only_changes")
        if settings.get("notify_enabled") and wanted:
            outcome["notified"] = _send(notify_fn, lines or [NOTHING_NEW_MESSAGE])
        return outcome
    finally:
        lock.release()


def scheduled_targets(conn: sqlite3.Connection, settings: dict) -> list[dict]:
    """Me first, then (if schedule_include_watched) accessible watched profiles with auto_scan = 1."""
    rows = conn.execute(
        """SELECT t.pk, t.is_me, a.username FROM targets t JOIN accounts a ON a.pk = t.pk
           WHERE t.is_me = 1 OR (? = 1 AND t.auto_scan = 1 AND t.is_accessible = 1)
           ORDER BY t.is_me DESC, t.added_at, t.pk""",
        (int(bool(settings.get("schedule_include_watched"))),),
    ).fetchall()
    return [{"pk": r["pk"], "is_me": bool(r["is_me"]), "username": r["username"]} for r in rows]


def _scan_target(target: dict, client_factory: ClientFactory | None,
                 session_loader: Callable[[], session_store.Session | None]) -> dict:
    try:
        with db.connection() as conn:
            job_id = jobs.create_job(conn, "scan", target["pk"], trigger="scheduled", status="running")
        # The loader re-reads session.json for every job: cookies refreshed by the previous scan are used.
        job = jobs.run_job(job_id, client_factory=client_factory, session_loader=session_loader)
    except Exception as exc:
        log.exception("Scan automatique de @%s impossible", target["username"])
        jobs.log_job_event(f"Scan automatique de @{target['username']} impossible.", exc=exc)
        job = {"id": None, "status": "failed", "result": None, "error_kind": "internal",
               "error": "Erreur interne pendant le scan automatique."}
    return collect_result(job, target)


def collect_result(job: dict, target: dict) -> dict:
    """TargetResult: what build_notification_lines needs about one scanned profile."""
    scan_id = (job.get("result") or {}).get("scan_id")
    events: dict[str, list[str]] = {etype: [] for etype in diff.EVENT_TYPES.values()}
    scan = None
    username = target["username"]
    with db.connection() as conn:
        account = accounts.get_account(conn, target["pk"])
        if account is not None:
            username = account["username"]
        if scan_id:
            scan = conn.execute("SELECT status, suspicious, error_kind, error FROM scans WHERE id = ?",
                                (scan_id,)).fetchone()
            for e in conn.execute("SELECT type, username FROM events WHERE scan_id = ? ORDER BY id", (scan_id,)):
                events.setdefault(e["type"], []).append(e["username"])
    return {
        "target_pk": str(target["pk"]),
        "username": username,
        "is_me": bool(target.get("is_me")),
        "job_id": job.get("id"),
        "status": job.get("status"),
        "error_kind": job.get("error_kind") or (scan["error_kind"] if scan is not None else None),
        "error": job.get("error") or (scan["error"] if scan is not None else None),
        "scan_id": scan_id,
        "scan_status": scan["status"] if scan is not None else None,
        "suspicious": bool(scan["suspicious"]) if scan is not None else False,
        "events": events,
    }


# --------------------------------------------------------------------------- #
# Notification text (pure)
# --------------------------------------------------------------------------- #
def has_changes(results: list[dict]) -> bool:
    """My followers gained/lost, or any list change of a watched profile."""
    for r in results:
        events = r.get("events") or {}
        if any(events.get(key) for key in (_ME_KEYS if r.get("is_me") else _WATCHED_KEYS)):
            return True
    return False


def _is_problem(r: dict) -> bool:
    return r.get("status") == "failed" or r.get("scan_status") == "incomplete" or bool(r.get("suspicious"))


def has_problems(results: list[dict]) -> bool:
    return any(_is_problem(r) for r in results)


def build_notification_lines(results: list[dict]) -> list[str]:
    """At most 3 lines of ~100 characters, most important first, e.g.:
    "Session Instagram expirée — reconnecte-toi.", "−2 abonnés : @x, @y",
    "+3 abonnés : @a, @b et 1 autre", "@lea.voyages : +1 / −0 abonnés". [] when nothing to say."""
    lines: list[str] = []
    session_line = _session_line(results)
    if session_line:
        lines.append(session_line)
    me = next((r for r in results if r.get("is_me")), None)
    if me is not None:
        events = me.get("events") or {}
        lost = list(events.get("follower_lost") or [])
        gained = list(events.get("follower_gained") or [])
        if lost:
            lines.append(_names_line(f"{MINUS}{len(lost)} {_plural(len(lost), 'abonné', 'abonnés')}", lost))
        if gained:
            lines.append(_names_line(f"+{len(gained)} {_plural(len(gained), 'abonné', 'abonnés')}", gained))
    watched = _watched_line([r for r in results if not r.get("is_me")])
    if watched:
        lines.append(watched)
    problems = _problems_line(results)
    if problems:
        lines.append(problems)
    return [_clip(line) for line in lines[:MAX_LINES]]


def _session_line(results: list[dict]) -> str | None:
    kinds = {r.get("error_kind") for r in results}
    if "login_required" in kinds or "no_session" in kinds:
        return SESSION_EXPIRED_LINE
    if "checkpoint" in kinds:
        return CHECKPOINT_LINE
    return None


def _watched_line(results: list[dict]) -> str | None:
    changed = []
    for r in results:
        events = r.get("events") or {}
        counts = [len(events.get(key) or []) for key in _WATCHED_KEYS]
        if any(counts):
            changed.append((r.get("username") or "?", *counts))
    if not changed:
        return None
    if len(changed) == 1:
        username, gained, lost, added, removed = changed[0]
        parts = []
        if gained or lost:
            parts.append(f"+{gained} / {MINUS}{lost} abonnés")
        if added or removed:
            parts.append(f"+{added} / {MINUS}{removed} abonnements")
        return f"@{username} : " + ", ".join(parts)
    names = [c[0] for c in changed]
    return _names_line(f"{len(names)} profils surveillés ont changé", names)


def _problems_line(results: list[dict]) -> str | None:
    problems = [r for r in results if _is_problem(r) and r.get("error_kind") not in SESSION_ERROR_KINDS]
    if not problems:
        return None
    if len(problems) > 1:
        return f"{len(problems)} scans demandent ton attention — ouvre InstaTracker."
    r = problems[0]
    who = f"@{r.get('username') or '?'}"
    if r.get("suspicious"):
        return f"{who} : changements inhabituels à confirmer dans InstaTracker."
    detail = r.get("error") or "ouvre InstaTracker pour les détails."
    if r.get("scan_status") == "incomplete":
        return f"Scan incomplet pour {who} : {detail}"
    return f"Échec du scan de {who} : {detail}"


def _plural(n: int, singular: str, plural: str) -> str:
    return singular if n <= 1 else plural


def _others(n: int) -> str:
    return f" et {n} {_plural(n, 'autre', 'autres')}" if n > 0 else ""


def _names_line(prefix: str, names: list[str]) -> str:
    """"prefix : @a, @b, @c et N autres", as many names as fit in MAX_LINE_LENGTH (at least one)."""
    shown: list[str] = []
    for name in names:
        candidate = [*shown, f"@{name}"]
        line = f"{prefix} : {', '.join(candidate)}{_others(len(names) - len(candidate))}"
        if shown and len(line) > MAX_LINE_LENGTH:
            break
        shown = candidate
    return f"{prefix} : {', '.join(shown)}{_others(len(names) - len(shown))}"


def _clip(line: str) -> str:
    return line if len(line) <= MAX_LINE_LENGTH else line[:MAX_LINE_LENGTH - 1].rstrip() + "…"


# --------------------------------------------------------------------------- #
# Notification + entry point
# --------------------------------------------------------------------------- #
def _default_notify(title: str, lines: list[str], url: str | None = None) -> bool:
    from .notify import notify  # lazy: Windows-specific module owned by another component
    return notify(title, lines, url=url)


def _send(notify_fn: NotifyFn, lines: list[str]) -> bool:
    try:
        return bool(notify_fn(TITLE, lines, url=config.base_url() + HISTORY_PATH))
    except Exception:
        log.exception("Notification impossible")
        return False


def main() -> int:
    """Entry point of the scheduled task (default data directory). 0 = ran, 1 = could not scan."""
    package_logger = logging.getLogger("instatracker")
    previous_level = package_logger.level
    handler: logging.Handler | None = None
    try:
        config.ensure_dirs()
        handler = logging.handlers.RotatingFileHandler(config.logs_dir() / "scheduled.log", maxBytes=1_000_000,
                                                       backupCount=1, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        package_logger.addHandler(handler)
        package_logger.setLevel(logging.INFO)
        db.init_db()
        outcome = run_scheduled()
        log.info("Scan automatique : %s, %d profil(s) scanné(s), notification %s.", outcome["status"],
                 len(outcome["results"]), "envoyée" if outcome["notified"] else "non envoyée")
        return int(outcome["exit_code"])
    except Exception:
        log.exception("Scan automatique : erreur inattendue")
        return 1
    finally:
        if handler is not None:
            package_logger.removeHandler(handler)
            handler.close()
        package_logger.setLevel(previous_level)


if __name__ == "__main__":
    sys.exit(main())
