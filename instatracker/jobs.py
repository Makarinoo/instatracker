"""Background jobs: progress reporting, job rows, the job runner and the worker thread.

A job is one unit of Instagram work (a scan, an engagement analysis). Jobs are
rows of the ``jobs`` table so that the server and the scheduled-task process
share them. Whoever runs a job must hold the :class:`~instatracker.locks.WorkerLock`
— hence a job found 'running' while the lock is free is stale (see
:func:`cleanup_stale`).

Progress (docs/SPEC.md §5.2) lives in memory in a :class:`JobContext` and is
persisted to ``jobs.progress_json`` at most every 0.5 s (immediately on phase
changes) through short-lived connections, so the UI can poll it.
"""
from __future__ import annotations

import copy
import logging
import math
import os
import sqlite3
import threading
import time
import traceback
from datetime import timedelta
from typing import Any, Callable, Mapping

from . import accounts, config, db, session_store, util
from .errors import Cancelled, InstaTrackerError, NoSession, NotFoundLocal, UserError
from .locks import WorkerLock
from .pacing import Pacer
from .session_store import Session

log = logging.getLogger(__name__)

JOB_KINDS = ("scan", "engagement")
TRIGGERS = ("manual", "scheduled", "demo")
FINISHED_STATUSES = ("done", "failed", "cancelled")

# Steps shown in the job popover, per kind: (phase key, French label).
STEPS: dict[str, list[tuple[str, str]]] = {
    "scan": [("profile", "Profil"), ("followers", "Abonnés"), ("following", "Abonnements"),
             ("analysis", "Analyse")],
    "engagement": [("profile", "Profil"), ("posts", "Publications"), ("likes", "J'aime"),
                   ("comments", "Commentaires"), ("analysis", "Analyse")],
}
# Share of the overall percentage taken by each phase (scaled by current/total inside the phase).
WEIGHTS: dict[str, dict[str, int]] = {
    "scan": {"profile": 5, "followers": 45, "following": 45, "analysis": 5},
    "engagement": {"profile": 5, "posts": 10, "likes": 40, "comments": 40, "analysis": 5},
}
# Default label when a phase starts (callers may pass their own `label`).
PHASE_LABELS: dict[str, str] = {
    "queued": "En attente…",
    "waiting_lock": "En attente : un autre scan est en cours…",
    "profile": "Lecture du profil…",
    "followers": "Récupération des abonnés…",
    "following": "Récupération des abonnements…",
    "analysis": "Analyse des changements…",
    "posts": "Lecture des publications…",
    "likes": "Récupération des j'aime…",
    "comments": "Récupération des commentaires…",
    "done": "Terminé",
}
_KIND_PHASE_LABELS: dict[tuple[str, str], str] = {("engagement", "analysis"): "Calcul des résultats…"}

PROGRESS_KEYS = ("phase", "label", "current", "total", "percent", "steps", "message", "wait_until",
                 "eta_seconds")

STARTING_LABEL = "Démarrage…"
CANCELLING_MESSAGE = "Annulation en cours…"
FINAL_LABELS = {"failed": "Échec", "cancelled": "Annulé", "interrupted": "Interrompu"}
STALE_ERROR = "Interrompu (InstaTracker a été fermé pendant l'opération)."
STALE_ERROR_KIND = "interrupted"
INTERNAL_ERROR = "Erreur interne inattendue ({name}). Les détails sont dans data/logs/jobs.log."

PROGRESS_INTERVAL = 0.5         # min seconds between two progress writes (phase changes are immediate)
CANCEL_POLL_INTERVAL = 1.0      # min seconds between two reads of jobs.cancel_requested
PROGRESS_BUSY_TIMEOUT_MS = 2000  # a progress write never waits long for the database
POLL_INTERVAL = 1.0             # worker: look for queued jobs (another process may add some)
LOCK_RETRY_INTERVAL = 2.0       # worker: retry the WorkerLock while another process works
IDLE_CLEANUP_INTERVAL = 5.0     # worker: when idle, look for stale 'running' rows this often
RECENT_WINDOW = timedelta(minutes=10)
RECENT_MAX = 5
LOG_MAX_BYTES = 1_000_000

ClientFactory = Callable[["JobContext", Session], Any]
SessionLoader = Callable[[], "Session | None"]


# --------------------------------------------------------------------------- #
# Log file (data/logs/jobs.log). Never log cookies or session content.
# --------------------------------------------------------------------------- #
_log_lock = threading.Lock()


def log_job_event(message: str, *, exc: BaseException | None = None) -> None:
    """Append a line (plus the traceback of `exc`) to data/logs/jobs.log. Never raises."""
    log.info(message)
    try:
        text = f"{time.strftime('%Y-%m-%d %H:%M:%S')} [pid {os.getpid()}] {message}\n"
        if exc is not None:
            text += "".join(traceback.format_exception(exc))
        path = config.logs_dir() / "jobs.log"
        with _log_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size > LOG_MAX_BYTES:
                os.replace(path, path.with_name("jobs.log.1"))
            with open(path, "a", encoding="utf-8") as f:
                f.write(text)
    except Exception:  # logging must never break a job
        pass


# --------------------------------------------------------------------------- #
# Progress helpers (pure)
# --------------------------------------------------------------------------- #
def phase_label(kind: str, phase: str) -> str:
    return _KIND_PHASE_LABELS.get((kind, phase)) or PHASE_LABELS.get(phase, "")


def build_steps(kind: str, phase: str) -> list[dict]:
    """[{"key", "label", "state": done|active|todo}] for the steps of `kind` at `phase`."""
    keys = [key for key, _ in STEPS.get(kind, [])]
    index = len(keys) if phase == "done" else (keys.index(phase) if phase in keys else -1)
    steps = []
    for i, (key, label) in enumerate(STEPS.get(kind, [])):
        state = "done" if i < index else "active" if i == index else "todo"
        steps.append({"key": key, "label": label, "state": state})
    return steps


def compute_percent(kind: str, phase: str, current: Any, total: Any) -> int:
    """Overall percentage: weights of finished phases + share of the current phase (0..99, 100 = done)."""
    if phase == "done":
        return 100
    order = [key for key, _ in STEPS.get(kind, [])]
    if phase not in order:
        return 0
    weights = WEIGHTS.get(kind, {})
    finished = sum(weights.get(key, 0) for key in order[:order.index(phase)])
    fraction = 0.0
    if isinstance(current, (int, float)) and isinstance(total, (int, float)) and total > 0:
        fraction = min(1.0, max(0.0, current / total))
    overall = sum(weights.get(key, 0) for key in order) or 100
    value = (finished + weights.get(phase, 0) * fraction) * 100 / overall
    return max(0, min(99, int(value)))


def initial_progress(kind: str, *, phase: str = "queued", label: str | None = None) -> dict:
    return {
        "phase": phase,
        "label": label or phase_label(kind, phase),
        "current": 0,
        "total": None,
        "percent": compute_percent(kind, phase, 0, None),
        "steps": build_steps(kind, phase),
        "message": None,
        "wait_until": None,
        "eta_seconds": None,
    }


def _ended_progress(kind: str, progress: Mapping | None, label: str) -> dict:
    """Progress of a job that stopped without finishing: same phase, no countdown."""
    p = {**initial_progress(kind), **dict(progress or {})}
    p.update(label=label, message=None, wait_until=None, eta_seconds=None)
    return p


# --------------------------------------------------------------------------- #
# JobContext
# --------------------------------------------------------------------------- #
class JobContext:
    """What a running job sees: its parameters, a pacer, progress reporting and cancellation."""

    def __init__(self, job_id: int | None, kind: str, target_pk: str | None, *, params: dict | None = None,
                 trigger: str = "manual", speed: str = "normal",
                 cancel_event: threading.Event | None = None, clock: Callable[[], float] = time.monotonic):
        self.job_id = int(job_id) if job_id is not None else None
        self.kind = kind
        self.target_pk = str(target_pk) if target_pk is not None else ""
        self.params = dict(params or {})
        self.trigger = trigger
        self._cancel_event = cancel_event if cancel_event is not None else threading.Event()
        self._clock = clock
        self._cancel_noticed = False
        self._last_cancel_poll = float("-inf")
        self._progress = initial_progress(kind)
        self._dirty = False
        self._last_write = float("-inf")
        self._phase_started = clock()
        self._phase_start_current = 0
        self._pause_started: float | None = None
        self._paused = 0.0
        self.pacer: Any = Pacer(speed, is_cancelled=self.is_cancelled)

    # -- progress ---------------------------------------------------------------
    def progress(self, **fields) -> None:
        """Merge `fields` into the progress (None clears a field).

        A new `phase` resets current/total/message/wait_until/eta (unless given in
        the same call) and the label (default label of the phase), recomputes the
        steps, and is persisted immediately; other updates at most every 0.5 s.
        `percent` and `eta_seconds` are computed unless given explicitly.
        """
        now = self._clock()
        p = self._progress
        new_phase = fields.get("phase")
        phase_changed = bool(new_phase) and new_phase != p["phase"]
        if phase_changed:
            self._start_phase(new_phase, fields, now)
        for key, value in fields.items():
            if key in ("phase", "steps") or key not in PROGRESS_KEYS:
                continue
            p[key] = value
        if "wait_until" in fields:
            self._track_pause(fields["wait_until"], now)
        if self._cancel_noticed:
            p["message"] = CANCELLING_MESSAGE
        p["steps"] = build_steps(self.kind, p["phase"])
        if fields.get("percent") is None:
            computed = compute_percent(self.kind, p["phase"], p["current"], p["total"])
            p["percent"] = 100 if p["phase"] == "done" else max(computed, int(p.get("percent") or 0))
        if "eta_seconds" not in fields and (phase_changed or "current" in fields or "total" in fields):
            p["eta_seconds"] = self._estimate_eta(now)
        if phase_changed or now - self._last_write >= PROGRESS_INTERVAL:
            self._write()
        else:
            self._dirty = True

    def snapshot(self) -> dict:
        return copy.deepcopy(self._progress)

    def flush(self) -> None:
        """Persist a throttled progress update now."""
        if self._dirty:
            self._write()

    def final_progress(self, status: str) -> dict:
        """Progress stored with the final job status (not persisted here)."""
        p = self._progress
        if status == "done":
            p.update(phase="done", label=phase_label(self.kind, "done"), current=0, total=None, percent=100,
                     steps=build_steps(self.kind, "done"))
        else:
            p["label"] = FINAL_LABELS.get(status, p["label"])
        p.update(message=None, wait_until=None, eta_seconds=None)
        self._dirty = False
        return self.snapshot()

    # -- cancellation -----------------------------------------------------------
    def cancel(self) -> None:
        self._cancel_event.set()

    def is_cancelled(self) -> bool:
        """In-memory flag, or jobs.cancel_requested (read at most once per second).

        Called every 0.25 s by the pacer while it sleeps, so it also flushes a
        throttled progress update (the UI then sees the last page count even
        during a long pause between two requests).
        """
        if not self._cancel_event.is_set() and self.job_id is not None:
            now = self._clock()
            if now - self._last_cancel_poll >= CANCEL_POLL_INTERVAL:
                self._last_cancel_poll = now
                if self._cancel_requested_in_db():
                    self._cancel_event.set()
        cancelled = self._cancel_event.is_set()
        if cancelled and not self._cancel_noticed:
            self._cancel_noticed = True
            self._progress["message"] = CANCELLING_MESSAGE
            self._dirty = True
        if self._dirty and self._clock() - self._last_write >= PROGRESS_INTERVAL:
            self._write()
        return cancelled

    def check_cancelled(self) -> None:
        if self.is_cancelled():
            raise Cancelled()

    # -- internals ----------------------------------------------------------------
    def _start_phase(self, phase: str, fields: dict, now: float) -> None:
        self._progress.update(phase=phase, label=phase_label(self.kind, phase), current=0, total=None,
                              message=None, wait_until=None, eta_seconds=None)
        self._phase_started = now
        current = fields.get("current")
        self._phase_start_current = current if isinstance(current, (int, float)) else 0
        self._pause_started = None
        self._paused = 0.0

    def _track_pause(self, wait_until: Any, now: float) -> None:
        """Time spent waiting for Instagram (backoff countdown) is excluded from the ETA rate."""
        if wait_until and self._pause_started is None:
            self._pause_started = now
        elif not wait_until and self._pause_started is not None:
            self._paused += now - self._pause_started
            self._pause_started = None

    def _estimate_eta(self, now: float) -> int | None:
        current, total = self._progress.get("current"), self._progress.get("total")
        if not isinstance(current, (int, float)) or not isinstance(total, (int, float)) or total <= 0:
            return None
        done = current - self._phase_start_current
        paused = self._paused + (now - self._pause_started if self._pause_started is not None else 0.0)
        elapsed = now - self._phase_started - paused
        remaining = total - current
        if remaining <= 0 or done <= 0 or elapsed <= 0:
            return None
        return int(math.ceil(remaining * elapsed / done))

    def _write(self) -> None:
        self._dirty = False
        self._last_write = self._clock()
        if self.job_id is None:
            return
        try:
            conn = db.connect()
            try:
                conn.execute(f"PRAGMA busy_timeout = {PROGRESS_BUSY_TIMEOUT_MS}")
                conn.execute("UPDATE jobs SET progress_json = ? WHERE id = ? AND status = 'running'",
                             (util.json_dumps(self._progress), self.job_id))
                conn.commit()
            finally:
                conn.close()
        except sqlite3.Error as exc:
            self._dirty = True  # retried on the next update
            log_job_event(f"Tâche {self.job_id} : progression non enregistrée ({exc}).")

    def _cancel_requested_in_db(self) -> bool:
        try:
            conn = db.connect()
            try:
                row = conn.execute("SELECT cancel_requested FROM jobs WHERE id = ?", (self.job_id,)).fetchone()
            finally:
                conn.close()
        except sqlite3.Error:
            return False
        return row is None or bool(row["cancel_requested"])  # a deleted job must stop too


# --------------------------------------------------------------------------- #
# Job rows
# --------------------------------------------------------------------------- #
def create_job(conn: sqlite3.Connection, kind: str, target_pk: str, *, params: dict | None = None,
               trigger: str = "manual", status: str = "queued") -> int:
    """Insert a job. status 'running' (scheduled run, demo seeding: the caller runs it right away
    with run_job) also sets pid and started_at. Commit before calling run_job."""
    if kind not in JOB_KINDS:
        raise UserError("Type de tâche inconnu.")
    if trigger not in TRIGGERS:
        raise UserError("Origine de tâche inconnue.")
    if status not in ("queued", "running"):
        raise UserError("Statut de tâche invalide.")
    if accounts.get_target(conn, str(target_pk)) is None:
        raise NotFoundLocal("Ce profil n'est pas suivi par InstaTracker.")
    now = util.now_iso()
    running = status == "running"
    progress = initial_progress(kind, label=STARTING_LABEL if running else None)
    cur = conn.execute(
        """INSERT INTO jobs (kind, target_pk, trigger, status, params_json, progress_json, pid, created_at,
                             started_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (kind, str(target_pk), trigger, status, util.json_dumps(params or {}), util.json_dumps(progress),
         os.getpid() if running else None, now, now if running else None),
    )
    return int(cur.lastrowid)


def get_job_row(conn: sqlite3.Connection, job_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM jobs WHERE id = ?", (int(job_id),)).fetchone()


def job_to_dict(conn: sqlite3.Connection, row: Mapping) -> dict:
    """Job JSON shape (docs/SPEC.md §5.2), with the target as an AccountRef."""
    target = None
    if row["target_pk"] is not None:
        account = accounts.get_account(conn, row["target_pk"])
        if account is not None:
            target = accounts.account_ref(account)
    progress = util.json_loads(row["progress_json"], None)
    if not isinstance(progress, dict) or not progress:
        progress = initial_progress(row["kind"])
    else:
        progress = {**initial_progress(row["kind"]), **progress}
    params = util.json_loads(row["params_json"], {})
    return {
        "id": row["id"],
        "kind": row["kind"],
        "trigger": row["trigger"],
        "status": row["status"],
        "target": target,
        "params": params if isinstance(params, dict) else {},
        "progress": progress,
        "result": util.json_loads(row["result_json"], None),
        "error_kind": row["error_kind"],
        "error": row["error"],
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
    }


def get_job(conn: sqlite3.Connection, job_id: int) -> dict | None:
    row = get_job_row(conn, job_id)
    return job_to_dict(conn, row) if row is not None else None


def claim_job(conn: sqlite3.Connection, job_id: int) -> bool:
    """Atomically move a queued job to 'running' (False if it is no longer queued)."""
    row = get_job_row(conn, job_id)
    if row is None:
        return False
    progress = initial_progress(row["kind"], label=STARTING_LABEL)
    cur = conn.execute(
        """UPDATE jobs SET status = 'running', pid = ?, started_at = ?, progress_json = ?
           WHERE id = ? AND status = 'queued'""",
        (os.getpid(), util.now_iso(), util.json_dumps(progress), int(job_id)),
    )
    return cur.rowcount == 1


def request_cancel(conn: sqlite3.Connection, job_id: int) -> sqlite3.Row:
    """Queued -> cancelled now; running -> cancel_requested = 1 (the runner stops within ~1 s).
    Finished jobs are left untouched. Returns the updated row."""
    row = get_job_row(conn, job_id)
    if row is None:
        raise NotFoundLocal("Tâche introuvable.")
    if row["status"] == "queued":
        progress = _ended_progress(row["kind"], util.json_loads(row["progress_json"], None),
                                   FINAL_LABELS["cancelled"])
        conn.execute(
            """UPDATE jobs SET status = 'cancelled', finished_at = ?, error_kind = ?, error = ?, progress_json = ?
               WHERE id = ? AND status = 'queued'""",
            (util.now_iso(), Cancelled.kind, Cancelled.default_message, util.json_dumps(progress), int(job_id)),
        )
    elif row["status"] == "running":
        progress = util.json_loads(row["progress_json"], None)
        progress = {**initial_progress(row["kind"]), **(progress if isinstance(progress, dict) else {})}
        progress["message"] = CANCELLING_MESSAGE
        conn.execute("UPDATE jobs SET cancel_requested = 1, progress_json = ? WHERE id = ? AND status = 'running'",
                     (util.json_dumps(progress), int(job_id)))
    return get_job_row(conn, job_id)


def has_running_work(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        """SELECT EXISTS(SELECT 1 FROM jobs WHERE status = 'running')
               OR EXISTS(SELECT 1 FROM scans WHERE status = 'running')
               OR EXISTS(SELECT 1 FROM engagement_runs WHERE status = 'running')"""
    ).fetchone()
    return bool(row[0])


def cleanup_stale(conn: sqlite3.Connection) -> int:
    """Only call while holding the WorkerLock: every 'running' job / scan / engagement run is then
    stale (its process died) -> 'failed' with STALE_ERROR. Snapshot rows of stale scans are deleted
    (failed scans keep no edges). Returns the number of rows marked failed."""
    now = util.now_iso()
    count = 0
    for row in conn.execute("SELECT id, kind, progress_json FROM jobs WHERE status = 'running'").fetchall():
        progress = _ended_progress(row["kind"], util.json_loads(row["progress_json"], None),
                                   FINAL_LABELS["interrupted"])
        conn.execute(
            """UPDATE jobs SET status = 'failed', error_kind = ?, error = ?, finished_at = ?, progress_json = ?
               WHERE id = ?""",
            (STALE_ERROR_KIND, STALE_ERROR, now, util.json_dumps(progress), row["id"]),
        )
        count += 1
    scan_ids = [r["id"] for r in conn.execute("SELECT id FROM scans WHERE status = 'running'").fetchall()]
    for scan_id in scan_ids:
        conn.execute("DELETE FROM scan_edges WHERE scan_id = ?", (scan_id,))
        conn.execute(
            """UPDATE scans SET status = 'failed', error_kind = ?, error = ?, finished_at = COALESCE(finished_at, ?)
               WHERE id = ?""",
            (STALE_ERROR_KIND, STALE_ERROR, now, scan_id),
        )
    count += len(scan_ids)
    cur = conn.execute(
        """UPDATE engagement_runs SET status = 'failed', error_kind = ?, error = ?, finished_at = ?
           WHERE status = 'running'""",
        (STALE_ERROR_KIND, STALE_ERROR, now),
    )
    return count + max(0, cur.rowcount)


# --------------------------------------------------------------------------- #
# Runner
# --------------------------------------------------------------------------- #
def run_job(job_id: int, *, client_factory: ClientFactory | None = None,
            session_loader: SessionLoader = session_store.load,
            cancel_event: threading.Event | None = None) -> dict:
    """Run an already-claimed job (status 'running') synchronously in this thread.

    Loads the session (None -> failed 'no_session'), builds the client
    (``client_factory(ctx, session)`` or ``IGClient(session, pacer=ctx.pacer)``)
    and dispatches on the kind. Cancelled -> 'cancelled'; InstaTrackerError ->
    'failed' with its kind/message; anything else -> 'failed' 'internal' (traceback
    in data/logs/jobs.log). Refreshed cookies are saved back (never for a demo
    session) and the client is always closed. `cancel_event` lets the caller
    (JobManager) cancel without a database round-trip. Returns the final Job dict.
    """
    with db.connection() as conn:
        row = get_job_row(conn, job_id)
        if row is None:
            raise NotFoundLocal("Tâche introuvable.")
        if row["status"] != "running":
            return job_to_dict(conn, row)
        settings = db.get_settings(conn)
    params = util.json_loads(row["params_json"], {})
    ctx = JobContext(row["id"], row["kind"], row["target_pk"], params=params if isinstance(params, dict) else {},
                     trigger=row["trigger"], speed=str(settings.get("scan_speed") or "normal"),
                     cancel_event=cancel_event)
    status, result, error_kind, error = "failed", None, None, None
    session: Session | None = None
    client: Any = None
    original_sessionid: str | None = None
    try:
        session = session_loader()
        if session is None:
            raise NoSession()
        original_sessionid = session.cookie(session_store.REQUIRED_COOKIE)
        client = _build_client(ctx, session, client_factory)
        result = _dispatch(ctx, client)
        status = "done"
    except Cancelled as exc:
        status, error_kind, error = "cancelled", exc.kind, exc.message
        log_job_event(f"Tâche {job_id} ({ctx.kind}) annulée.")
    except InstaTrackerError as exc:
        status, error_kind, error = "failed", exc.kind, exc.message
        detail = f" [{exc.detail}]" if exc.detail else ""
        log_job_event(f"Tâche {job_id} ({ctx.kind}) en échec : {exc.kind} — {exc.message}{detail}")
    except Exception as exc:
        status, error_kind, error = "failed", "internal", INTERNAL_ERROR.format(name=type(exc).__name__)
        log_job_event(f"Tâche {job_id} ({ctx.kind}) : erreur interne.", exc=exc)
    finally:
        if client is not None:
            _save_refreshed_cookies(session, client, original_sessionid)
            _close_client(client)
    return _finish_job(ctx, status, result, error_kind, error)


def _build_client(ctx: JobContext, session: Session, client_factory: ClientFactory | None) -> Any:
    if client_factory is None:
        from .ig_client import IGClient  # lazy: heavy module, owned by another component
        return IGClient(session, pacer=ctx.pacer)
    client = client_factory(ctx, session)
    pacer = getattr(client, "pacer", None)
    if pacer is not None and callable(getattr(pacer, "sleep", None)) and callable(getattr(pacer, "wait", None)):
        # Backoff waits (retry.call_with_backoff -> ctx.pacer.sleep) follow the client's own pacing:
        # instant while seeding the demo, short sleeps in demo mode.
        ctx.pacer = pacer
    return client


def _dispatch(ctx: JobContext, client: Any) -> dict:
    if ctx.kind == "scan":
        from . import scanner
        return {"scan_id": scanner.run_scan(ctx, client)}
    if ctx.kind == "engagement":
        from . import engagement
        return {"run_id": engagement.run_engagement(ctx, client)}
    raise UserError("Type de tâche inconnu.")


def _save_refreshed_cookies(session: Session | None, client: Any, original_sessionid: str | None) -> None:
    """Instagram refreshes some cookies through Set-Cookie: keep them for the next requests.

    Skipped for demo sessions, when the client exports nothing or no session cookie,
    and when the stored session changed meanwhile (logout or new login): a job must
    never overwrite or destroy the session file.
    """
    if session is None or session.demo:
        return
    try:
        cookies = client.exported_cookies()
        if not cookies or not any(c.get("name") == session_store.REQUIRED_COOKIE and c.get("value")
                                  for c in cookies):
            return
        current = session_store.load()
        if (current is None or current.user_pk != session.user_pk
                or current.cookie(session_store.REQUIRED_COOKIE) != original_sessionid):
            return
        if cookies == current.cookies:
            return
        current.cookies = list(cookies)
        session_store.save(current)
    except Exception as exc:
        log_job_event("Impossible d'enregistrer les cookies rafraîchis.", exc=exc)


def _close_client(client: Any) -> None:
    try:
        client.close()
    except Exception as exc:
        log_job_event("Erreur à la fermeture du client Instagram.", exc=exc)


def _finish_job(ctx: JobContext, status: str, result: dict | None, error_kind: str | None,
                error: str | None) -> dict:
    progress = ctx.final_progress(status)
    finished_at = util.now_iso()
    with db.connection() as conn:
        conn.execute(
            """UPDATE jobs SET status = ?, result_json = ?, error_kind = ?, error = ?, finished_at = ?,
                              progress_json = ?
               WHERE id = ?""",
            (status, util.json_dumps(result) if result is not None else None, error_kind, error, finished_at,
             util.json_dumps(progress), ctx.job_id),
        )
        row = get_job_row(conn, ctx.job_id)
        if row is not None:
            return job_to_dict(conn, row)
    # The job row disappeared meanwhile (its target was deleted): report what happened anyway.
    return {"id": ctx.job_id, "kind": ctx.kind, "trigger": ctx.trigger, "status": status, "target": None,
            "params": ctx.params, "progress": progress, "result": result, "error_kind": error_kind,
            "error": error, "created_at": None, "started_at": None, "finished_at": finished_at}


def _fail_job(job_id: int, exc: BaseException) -> None:
    """Last resort when run_job itself crashed: don't leave the job 'running'."""
    try:
        with db.connection() as conn:
            conn.execute(
                """UPDATE jobs SET status = 'failed', error_kind = 'internal', error = ?, finished_at = ?
                   WHERE id = ? AND status = 'running'""",
                (INTERNAL_ERROR.format(name=type(exc).__name__), util.now_iso(), int(job_id)),
            )
    except Exception as inner:
        log_job_event(f"Tâche {job_id} : impossible d'enregistrer l'échec.", exc=inner)


# --------------------------------------------------------------------------- #
# Worker
# --------------------------------------------------------------------------- #
class JobManager:
    """Runs queued jobs one at a time in a daemon thread (server side)."""

    def __init__(self, *, client_factory: ClientFactory | None = None,
                 session_loader: SessionLoader = session_store.load, lock: WorkerLock | None = None,
                 poll_interval: float = POLL_INTERVAL, lock_retry_interval: float = LOCK_RETRY_INTERVAL):
        self._client_factory = client_factory
        self._session_loader = session_loader
        self._lock = lock or WorkerLock()
        self._poll_interval = poll_interval
        self._lock_retry_interval = lock_retry_interval
        self._wake = threading.Event()
        self._stopping = threading.Event()
        self._state = threading.Lock()
        self._thread: threading.Thread | None = None
        self._current: tuple[int, threading.Event] | None = None
        self._waiting_marked: int | None = None
        self._last_idle_cleanup = float("-inf")

    # -- lifecycle ------------------------------------------------------------------
    def start(self) -> None:
        with self._state:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stopping.clear()
            self._thread = threading.Thread(target=self._loop, name="instatracker-jobs", daemon=True)
            self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        """Cancel the running job (if any) and wait for the worker thread to end."""
        self._stopping.set()
        with self._state:
            current, thread = self._current, self._thread
        if current is not None:
            current[1].set()
        self._wake.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)

    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # -- API ------------------------------------------------------------------------
    def enqueue(self, kind: str, target_pk: str, *, params: dict | None = None, trigger: str = "manual") -> dict:
        """Queue a job; if one with the same kind+target is queued or running, return it instead."""
        with db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")  # dedupe check + insert are atomic across threads/processes
            row = conn.execute(
                """SELECT * FROM jobs WHERE kind = ? AND target_pk = ? AND status IN ('queued', 'running')
                   ORDER BY id LIMIT 1""",
                (kind, str(target_pk)),
            ).fetchone()
            if row is None:
                job_id = create_job(conn, kind, str(target_pk), params=params, trigger=trigger)
                row = get_job_row(conn, job_id)
            job = job_to_dict(conn, row)
        self._wake.set()
        return job

    def cancel(self, job_id: int) -> dict:
        with db.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = request_cancel(conn, job_id)
            job = job_to_dict(conn, row)
        with self._state:
            current = self._current
        if current is not None and current[0] == int(job_id):
            current[1].set()
        self._wake.set()
        return job

    def active(self) -> dict:
        """{"current": running Job|None, "queued": [oldest first], "recent": [finished < 10 min, newest first]}"""
        since = util.to_iso(util.utcnow() - RECENT_WINDOW)
        with db.connection() as conn:
            current = conn.execute("SELECT * FROM jobs WHERE status = 'running' ORDER BY id DESC LIMIT 1").fetchone()
            queued = conn.execute("SELECT * FROM jobs WHERE status = 'queued' ORDER BY id").fetchall()
            recent = conn.execute(
                """SELECT * FROM jobs WHERE status IN ('done', 'failed', 'cancelled') AND finished_at >= ?
                   ORDER BY finished_at DESC, id DESC LIMIT ?""",
                (since, RECENT_MAX),
            ).fetchall()
            return {
                "current": job_to_dict(conn, current) if current is not None else None,
                "queued": [job_to_dict(conn, r) for r in queued],
                "recent": [job_to_dict(conn, r) for r in recent],
            }

    def get(self, job_id: int) -> dict | None:
        with db.connection() as conn:
            return get_job(conn, job_id)

    # -- worker thread -----------------------------------------------------------------
    def _loop(self) -> None:
        while not self._stopping.is_set():
            self._wake.clear()
            try:
                delay = self._tick()
            except Exception as exc:  # the worker never dies
                log_job_event("Erreur dans la boucle des tâches.", exc=exc)
                delay = self._poll_interval
            if delay > 0 and not self._stopping.is_set():
                self._wake.wait(delay)

    def _tick(self) -> float:
        """Run at most one job. Returns how long to wait before the next tick."""
        job_id = self._next_queued_id()
        if job_id is None:
            self._waiting_marked = None
            self._cleanup_when_idle()
            return self._poll_interval
        if not self._lock.acquire():
            self._mark_waiting(job_id)  # e.g. the scheduled task is scanning
            return self._lock_retry_interval
        try:
            if self._stopping.is_set():
                return 0.0
            with db.connection() as conn:
                cleanup_stale(conn)
                claimed = claim_job(conn, job_id)
            if claimed:
                self._waiting_marked = None
                self._execute(job_id)
        finally:
            self._lock.release()
        return 0.0

    def _execute(self, job_id: int) -> None:
        event = threading.Event()
        with self._state:
            self._current = (job_id, event)
        if self._stopping.is_set():
            event.set()
        try:
            run_job(job_id, client_factory=self._client_factory, session_loader=self._session_loader,
                    cancel_event=event)
        except Exception as exc:
            log_job_event(f"Tâche {job_id} : le lancement a échoué.", exc=exc)
            _fail_job(job_id, exc)
        finally:
            with self._state:
                self._current = None

    def _next_queued_id(self) -> int | None:
        with db.connection() as conn:
            row = conn.execute("SELECT id FROM jobs WHERE status = 'queued' ORDER BY id LIMIT 1").fetchone()
        return int(row["id"]) if row is not None else None

    def _mark_waiting(self, job_id: int) -> None:
        if self._waiting_marked == job_id:
            return
        with db.connection() as conn:
            row = get_job_row(conn, job_id)
            if row is None:
                return
            progress = initial_progress(row["kind"], phase="waiting_lock")
            conn.execute("UPDATE jobs SET progress_json = ? WHERE id = ? AND status = 'queued'",
                         (util.json_dumps(progress), int(job_id)))
        self._waiting_marked = job_id

    def _cleanup_when_idle(self) -> None:
        """'running' rows left by a crashed process are cleaned as soon as the lock is free."""
        now = time.monotonic()
        if now - self._last_idle_cleanup < IDLE_CLEANUP_INTERVAL:
            return
        self._last_idle_cleanup = now
        with db.connection() as conn:
            if not has_running_work(conn):
                return
        if not self._lock.acquire():
            return  # another process is working: its rows are not stale
        try:
            with db.connection() as conn:
                count = cleanup_stale(conn)
            if count:
                log_job_event(f"{count} opération(s) interrompue(s) marquée(s) en échec.")
        finally:
            self._lock.release()
