"""HTTP API (docs/SPEC.md §9.3–§9.6): thin handlers over the read models and services.

Every handler is a sync function (FastAPI runs it in its thread pool) that opens
short-lived connections with ``with db.connection() as conn:`` and delegates to
insights / diff / compare / export_import / engagement / jobs / login_manager /
scheduler / avatars. Errors are raised as ``errors.InstaTrackerError`` and turned
into ``{"error": {"kind", "message"}}`` by the server's exception handlers.

The services live on ``request.app.state`` (see server.create_app):
``job_manager``, ``login_manager``, ``ig_client_factory`` (one-off Instagram
lookups) and ``server`` (the uvicorn.Server, for POST /api/shutdown).
"""
from __future__ import annotations

import logging
import os
import re
import sqlite3
import tempfile
import threading
from contextlib import contextmanager
from typing import Any, Callable, Iterator

from fastapi import APIRouter, Body, File, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt, StrictStr
from starlette.background import BackgroundTask

from . import accounts, compare, config, db, diff, engagement, export_import, insights, login_manager, notify
from . import scheduler, session_store, util
from .errors import Conflict, InstaTrackerError, NoSession, NotFound, NotFoundLocal, PrivateProfile, UserError
from .models import Profile
from .session_store import Session

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api")

USERNAME_RE = re.compile(r"[a-z0-9._]{1,30}")       # Instagram usernames: letters, digits, "." and "_"
SCHEDULE_KEYS = ("schedule_enabled", "schedule_time", "schedule_random_minutes", "schedule_include_watched",
                 "notify_enabled", "notify_only_changes")
TASK_KEYS = ("schedule_enabled", "schedule_time", "schedule_random_minutes")   # what the Windows task depends on
THEMES = ("auto", "light", "dark")
SHUTDOWN_DELAY = 0.5        # seconds: lets the {"ok": true} response leave before uvicorn stops
AVATAR_CACHE = "max-age=86400"
_UNSET: Any = object()

# Validation rules of PATCH /api/settings: ("bool",) | ("int", lo, hi) | ("number", lo, hi) | ("choice", values)
# | ("time",). Every key of config.DEFAULT_SETTINGS has one.
SETTING_RULES: dict[str, tuple] = {
    "scan_speed": ("choice", tuple(config.SPEED_PRESETS)),
    "lost_check_enabled": ("bool",),
    "lost_check_max": ("int", 0, 200),
    "integrity_tolerance_ratio": ("number", 0.0, 0.5),
    "integrity_tolerance_min": ("int", 0, 1000),
    "suspicious_loss_ratio": ("number", 0.01, 1.0),
    "suspicious_loss_min": ("int", 1, 10_000),
    "hide_verified_not_following_back": ("bool",),
    "follow_unfollow_days": ("int", 1, 365),
    "engagement_posts": ("int", 1, engagement.MAX_POSTS),
    "schedule_enabled": ("bool",),
    "schedule_time": ("time",),
    "schedule_random_minutes": ("int", 0, scheduler.MAX_RANDOM_MINUTES),
    "schedule_include_watched": ("bool",),
    "notify_enabled": ("bool",),
    "notify_only_changes": ("bool",),
    "theme": ("choice", THEMES),
}


class SessionNeeded(Conflict):
    """A job was requested while no Instagram account is connected (HTTP 409, docs/SPEC.md §9.4)."""

    kind = "no_session"
    default_message = "Connecte-toi à Instagram pour lancer un scan."


# --------------------------------------------------------------------------- #
# Request bodies (unknown fields are refused: the server error handler answers 400 in French)
# --------------------------------------------------------------------------- #
class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AddTargetBody(_Body):
    username: StrictStr


class TargetPatchBody(_Body):
    auto_scan: StrictBool


class FlagsBody(_Body):
    whitelisted: StrictBool | None = None
    handled: StrictBool | None = None
    note: StrictStr | None = None


class EngagementBody(_Body):
    posts: StrictInt | None = None


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _job_manager(request: Request):
    return request.app.state.job_manager


def _login_manager(request: Request):
    return request.app.state.login_manager


@contextmanager
def _writing() -> Iterator[sqlite3.Connection]:
    """A write transaction that takes the write lock first (read-then-write without SQLITE_BUSY surprises)."""
    with db.connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        yield conn


def _require_target(conn: sqlite3.Connection, pk: str) -> sqlite3.Row:
    row = accounts.get_target(conn, str(pk))
    if row is None:
        raise NotFoundLocal(insights.MSG_UNKNOWN_TARGET)
    return row


def _require_session_for_job(message: str | None = None) -> Session:
    session = session_store.load()
    if session is None:
        raise SessionNeeded(message)
    return session


def _today() -> str:
    """Local date AAAA-MM-JJ (download file names)."""
    return util.utcnow().astimezone().strftime("%Y-%m-%d")


def default_ig_client(session: Session):
    """One-off Instagram client of the API (profile lookup, session check): no pacing delay."""
    from .ig_client import IGClient   # lazy: only needed when the API talks to Instagram
    from .pacing import Pacer

    return IGClient(session, pacer=Pacer.instant())


def _keep_refreshed_cookies(session: Session, client: Any) -> None:
    """Instagram may refresh cookies (Set-Cookie) on a lookup: keep them, like jobs do.

    Never for a demo session, never without a session cookie, never over a session
    that changed meanwhile (new login or logout).
    """
    if session.demo:
        return
    try:
        cookies = client.exported_cookies()
        if not any(c.get("name") == session_store.REQUIRED_COOKIE and c.get("value") for c in cookies):
            return
        current = session_store.load()
        if (current is None or current.user_pk != session.user_pk
                or current.cookie(session_store.REQUIRED_COOKIE) != session.cookie(session_store.REQUIRED_COOKIE)):
            return
        if cookies != current.cookies:
            current.cookies = list(cookies)
            session_store.save(current)
    except Exception:
        log.warning("Could not keep the cookies refreshed by Instagram", exc_info=True)


def _instagram_call(request: Request, session: Session, fn: Callable[[Any], Any]) -> Any:
    """Run ``fn(client)`` with a one-off client (outside any database transaction), then close it."""
    client = request.app.state.ig_client_factory(session)
    try:
        return fn(client)
    finally:
        _keep_refreshed_cookies(session, client)
        try:
            client.close()
        except Exception:
            log.warning("Could not close the Instagram client", exc_info=True)


# --------------------------------------------------------------------------- #
# §9.3 Session
# --------------------------------------------------------------------------- #
@router.get("/health")
def health() -> dict:
    return {"ok": True, "app": config.APP_NAME, "version": config.VERSION, "demo": config.is_demo()}


def _session_user(session: Session) -> dict:
    with db.connection() as conn:
        account = accounts.get_account(conn, session.user_pk)
        target = accounts.get_target(conn, session.user_pk)
    if account is not None:
        user = accounts.account_ref(account)
    else:
        user = {"pk": session.user_pk, "username": session.username, "full_name": "", "is_private": False,
                "is_verified": False, "avatar": accounts.avatar_url(session.user_pk), "status": "active"}
    user["followers_count"] = target["followers_count"] if target is not None else None
    user["following_count"] = target["following_count"] if target is not None else None
    return user


@router.get("/session")
def get_session(request: Request) -> dict:
    session = session_store.load()
    return {
        "connected": session is not None,
        "demo": config.is_demo(),
        "user": _session_user(session) if session is not None else None,
        "login": _login_manager(request).state(),
    }


@router.post("/session/login")
def session_login(request: Request) -> dict:
    return {"login": _login_manager(request).start("login")}


@router.post("/session/open-instagram")
def session_open_instagram(request: Request) -> dict:
    return {"login": _login_manager(request).start("open")}


@router.post("/session/check")
def session_check(request: Request) -> dict:
    """One Instagram request: is the stored session still accepted?"""
    session = session_store.load()
    if session is None:
        return {"valid": False, "user": None, "error": {"kind": NoSession.kind, "message": NoSession.default_message}}
    try:
        profile: Profile = _instagram_call(request, session, lambda client: client.current_user())
    except InstaTrackerError as exc:
        return {"valid": False, "user": None, "error": {"kind": exc.kind, "message": exc.message}}
    with db.connection() as conn:
        accounts.upsert_profile(conn, profile, util.now_iso())
        user = accounts.account_ref(accounts.get_account(conn, profile.pk))
    return {"valid": True, "user": user, "error": None}


def _cancel_all_jobs(job_manager) -> None:
    active = job_manager.active()
    for job in [active["current"], *active["queued"]]:
        if job is None:
            continue
        try:
            job_manager.cancel(job["id"])
        except NotFoundLocal:
            pass


@router.post("/session/logout")
def session_logout(request: Request) -> dict:
    """Forget the Instagram session; running and queued jobs stop (they would keep using it)."""
    manager = _login_manager(request)
    manager.cancel()
    _cancel_all_jobs(_job_manager(request))
    login_manager.logout()
    manager.reset()
    return {"connected": False}


# --------------------------------------------------------------------------- #
# §9.4 Targets
# --------------------------------------------------------------------------- #
@router.get("/targets")
def list_targets() -> dict:
    with db.connection() as conn:
        return {"items": insights.list_targets(conn)}


def _tracked_conflict(username: str, is_me: bool) -> Conflict:
    if is_me:
        return Conflict("C'est ton propre compte : il est déjà suivi par InstaTracker.")
    return Conflict(f"@{username} est déjà dans tes profils surveillés.")


def _private_message(profile: Profile) -> str:
    if profile.requested_by_viewer:
        return (f"@{profile.username} est un compte privé et ta demande d'abonnement est en attente : "
                "tu pourras le surveiller dès qu'elle sera acceptée.")
    return f"@{profile.username} est un compte privé : abonne-toi d'abord à ce compte pour pouvoir le surveiller."


@router.post("/targets")
def add_target(body: AddTargetBody, request: Request) -> dict:
    """Look the profile up on Instagram, then add it to the watched profiles."""
    name = util.normalize_username(body.username)
    if not USERNAME_RE.fullmatch(name):
        raise UserError("Pseudo Instagram invalide : écris par exemple @lea.voyages ou colle le lien du profil.")
    session = session_store.load()
    if session is None:
        raise NoSession("Connecte-toi à Instagram pour ajouter un profil.")
    with db.connection() as conn:
        row = conn.execute("""SELECT t.is_me FROM targets t JOIN accounts a ON a.pk = t.pk
                              WHERE a.username = ?""", (name,)).fetchone()
    if row is not None:
        raise _tracked_conflict(name, bool(row["is_me"]))
    try:
        profile: Profile = _instagram_call(request, session, lambda client: client.profile_by_username(name))
    except NotFound:
        raise NotFound(f"Aucun compte Instagram « @{name} » : vérifie le pseudo.") from None
    is_me = str(profile.pk) == str(session.user_pk)
    not_followed = profile.followed_by_viewer is False or (profile.followed_by_viewer is None
                                                           and bool(profile.requested_by_viewer))
    if profile.is_private and not_followed and not is_me:
        raise PrivateProfile(_private_message(profile))
    with _writing() as conn:
        existing = accounts.get_target(conn, profile.pk)
        if existing is not None or is_me:
            raise _tracked_conflict(profile.username, is_me or bool(existing["is_me"]))
        now = util.now_iso()
        accounts.upsert_profile(conn, profile, now)
        accounts.ensure_target(conn, profile.pk, auto_scan=True)
        accounts.update_target_from_profile(conn, profile, now)
        return insights.target_summary(conn, profile.pk)


@router.get("/targets/{pk}")
def get_target(pk: str) -> dict:
    with db.connection() as conn:
        return insights.target_summary(conn, pk)


@router.patch("/targets/{pk}")
def patch_target(pk: str, body: TargetPatchBody) -> dict:
    with _writing() as conn:
        target = _require_target(conn, pk)
        if target["is_me"] and not body.auto_scan:
            raise Conflict("Ton compte fait toujours partie du scan automatique.")
        conn.execute("UPDATE targets SET auto_scan = ? WHERE pk = ?", (int(body.auto_scan), target["pk"]))
        return insights.target_summary(conn, target["pk"])


@router.delete("/targets/{pk}")
def delete_target(pk: str) -> dict:
    """Stop watching a profile: its scans, events and analyses are deleted (the accounts stay)."""
    with _writing() as conn:
        target = _require_target(conn, pk)
        if target["is_me"]:
            raise Conflict("Ton propre compte ne peut pas être retiré.")
        if diff.has_active_job(conn, target["pk"]):
            raise Conflict("Un scan ou une analyse de ce profil est en cours : réessaie quand ce sera terminé.")
        conn.execute("DELETE FROM targets WHERE pk = ?", (target["pk"],))
    return {"ok": True}


@router.get("/targets/{pk}/overview")
def target_overview(pk: str) -> dict:
    with db.connection() as conn:
        return insights.overview(conn, pk)


def _relation_filters(scan_id: int | None, q: str | None, hide_verified: bool | None,
                      hide_whitelisted: bool | None, hide_handled: bool | None, sort: str | None) -> dict:
    return {"scan_id": scan_id, "q": q, "hide_verified": hide_verified, "hide_whitelisted": hide_whitelisted,
            "hide_handled": bool(hide_handled), "sort": sort or "recent"}


@router.get("/targets/{pk}/relations")
def target_relations(pk: str, list_name: str = Query(alias="list"), scan_id: int | None = None,
                     q: str | None = None, hide_verified: bool | None = None, hide_whitelisted: bool | None = None,
                     hide_handled: bool | None = None, sort: str | None = None, offset: int = 0,
                     limit: int = 200) -> dict:
    filters = _relation_filters(scan_id, q, hide_verified, hide_whitelisted, hide_handled, sort)
    with db.connection() as conn:
        return insights.relations(conn, pk, list_name, offset=offset, limit=limit, **filters)


@router.get("/targets/{pk}/relations.csv")
def target_relations_csv(pk: str, list_name: str = Query(alias="list"), scan_id: int | None = None,
                         q: str | None = None, hide_verified: bool | None = None,
                         hide_whitelisted: bool | None = None, hide_handled: bool | None = None,
                         sort: str | None = None) -> Response:
    filters = _relation_filters(scan_id, q, hide_verified, hide_whitelisted, hide_handled, sort)
    with db.connection() as conn:
        text = insights.relations_csv(conn, pk, list_name, **filters)
        username = accounts.get_account(conn, str(pk))["username"]
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", username) or "compte"
    filename = f"instatracker-{safe}-{list_name}-{_today()}.csv"
    return Response(("\ufeff" + text).encode("utf-8"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@router.get("/targets/{pk}/scans")
def target_scans(pk: str) -> dict:
    with db.connection() as conn:
        return {"items": insights.scans_list(conn, pk)}


@router.get("/targets/{pk}/events")
def target_events(pk: str, types: str | None = None, limit: int = 100, before_id: int | None = None) -> dict:
    wanted = [t for t in (types or "").split(",") if t.strip()] or None
    with db.connection() as conn:
        return insights.events(conn, pk, types=wanted, limit=limit, before_id=before_id)


@router.get("/targets/{pk}/compare-scans")
def target_compare_scans(pk: str, a: int, b: int) -> dict:
    with db.connection() as conn:
        return insights.compare_scans(conn, pk, a, b)


@router.post("/targets/{pk}/mark-seen")
def target_mark_seen(pk: str) -> dict:
    with _writing() as conn:
        insights.mark_seen(conn, pk)
    return {"ok": True}


@router.post("/targets/{pk}/scan")
def target_scan(pk: str, request: Request) -> dict:
    with db.connection() as conn:
        target = _require_target(conn, pk)
    _require_session_for_job()
    return _job_manager(request).enqueue("scan", target["pk"])


@router.get("/targets/{pk}/follow-unfollow")
def target_follow_unfollow(pk: str, days: int | None = None) -> dict:
    with db.connection() as conn:
        return insights.follow_unfollow(conn, pk, days=days)


@router.get("/targets/{pk}/engagement")
def target_engagement(pk: str) -> dict:
    with db.connection() as conn:
        target = _require_target(conn, pk)
        return engagement.engagement_report(conn, target["pk"])


@router.post("/targets/{pk}/engagement")
def target_start_engagement(pk: str, request: Request, body: EngagementBody | None = None) -> dict:
    posts = body.posts if body is not None else None
    if posts is not None and not 1 <= posts <= engagement.MAX_POSTS:
        raise UserError(f"Choisis entre 1 et {engagement.MAX_POSTS} publications à analyser.")
    with db.connection() as conn:
        target = _require_target(conn, pk)
        if diff.latest_baseline(conn, target["pk"]) is None:
            raise UserError(engagement.NO_BASELINE_MESSAGE)
    _require_session_for_job("Connecte-toi à Instagram pour lancer une analyse.")
    params = {"posts": posts} if posts is not None else None
    return _job_manager(request).enqueue("engagement", target["pk"], params=params)


# --------------------------------------------------------------------------- #
# §9.4 Scans and jobs
# --------------------------------------------------------------------------- #
@router.get("/scans/{scan_id}")
def get_scan(scan_id: int) -> dict:
    with db.connection() as conn:
        return insights.scan_detail(conn, scan_id)


@router.post("/scans/{scan_id}/confirm")
def confirm_scan(scan_id: int) -> dict:
    with _writing() as conn:
        diff.confirm_suspicious(conn, scan_id)
        return insights.scan_summary(diff.get_scan(conn, scan_id))


@router.post("/scans/{scan_id}/force")
def force_scan(scan_id: int) -> dict:
    with _writing() as conn:
        diff.force_complete(conn, scan_id, db.get_settings(conn))
        return insights.scan_summary(diff.get_scan(conn, scan_id))


@router.delete("/scans/{scan_id}")
def delete_scan(scan_id: int) -> dict:
    with _writing() as conn:
        diff.delete_scan(conn, scan_id)
    return {"ok": True}


@router.get("/jobs/active")
def jobs_active(request: Request) -> dict:
    return _job_manager(request).active()


@router.get("/jobs/{job_id}")
def get_job(job_id: int, request: Request) -> dict:
    job = _job_manager(request).get(job_id)
    if job is None:
        raise NotFoundLocal("Tâche introuvable.")
    return job


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: int, request: Request) -> dict:
    return _job_manager(request).cancel(job_id)


# --------------------------------------------------------------------------- #
# §9.6 Analyses, accounts, compare, import
# --------------------------------------------------------------------------- #
@router.get("/compare")
def compare_targets(a: str, b: str) -> dict:
    with db.connection() as conn:
        return compare.compare_targets(conn, a, b)


@router.get("/accounts/{pk}")
def account_card(pk: str) -> dict:
    with db.connection() as conn:
        return insights.account_card(conn, pk)


@router.patch("/accounts/{pk}/flags")
def account_flags(pk: str, body: FlagsBody) -> dict:
    with _writing() as conn:
        return insights.set_flags(conn, pk, whitelisted=body.whitelisted, handled=body.handled, note=body.note)


@router.get("/whitelist")
def get_whitelist() -> dict:
    with db.connection() as conn:
        return {"items": insights.whitelist(conn)}


@router.get("/search")
def search(q: str = "", limit: int = 20) -> dict:
    with db.connection() as conn:
        return {"items": insights.search(conn, q, limit=limit)}


@router.get("/import")
def get_import() -> dict:
    with db.connection() as conn:
        return {"import": export_import.export_status(conn)}


@router.post("/import")
def post_import(file: UploadFile = File(...)) -> dict:
    data = file.file.read(export_import.MAX_ARCHIVE_BYTES + 1)
    if len(data) > export_import.MAX_ARCHIVE_BYTES:
        raise export_import.ExportFormatError(export_import.TOO_BIG_MESSAGE)
    return export_import.import_export(data, file.filename or "")


@router.delete("/import")
def delete_import() -> dict:
    with _writing() as conn:
        export_import.delete_imports(conn)
    return {"ok": True}


@router.get("/pending-requests")
def pending_requests() -> dict:
    with db.connection() as conn:
        return insights.pending_requests(conn)


# --------------------------------------------------------------------------- #
# §9.6 Settings and automatic scan
# --------------------------------------------------------------------------- #
def _setting_error(key: str, expected: str) -> UserError:
    return UserError(f"Réglage « {key} » invalide : {expected}.")


def _clean_setting(key: str, value: Any) -> Any:
    rule = SETTING_RULES[key]
    kind = rule[0]
    if kind == "bool":
        if not isinstance(value, bool):
            raise _setting_error(key, "true ou false attendu")
        return value
    if kind == "int":
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        if isinstance(value, bool) or not isinstance(value, int) or not rule[1] <= value <= rule[2]:
            raise _setting_error(key, f"nombre entier entre {rule[1]} et {rule[2]} attendu")
        return value
    if kind == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not rule[1] <= value <= rule[2]:
            raise _setting_error(key, f"nombre entre {rule[1]} et {rule[2]} attendu")
        return float(value)
    if kind == "choice":
        if value not in rule[1]:
            raise _setting_error(key, "valeurs possibles : " + ", ".join(rule[1]))
        return value
    if not isinstance(value, str):                               # "time"
        raise _setting_error(key, "heure au format HH:MM attendue")
    hour, minute = scheduler.parse_time(value)
    return f"{hour:02d}:{minute:02d}"


def validate_settings(values: Any, *, allowed: tuple[str, ...] | None = None) -> dict:
    """Checked and normalised copy of a partial settings object (UserError on unknown keys / bad values)."""
    if not isinstance(values, dict):
        raise UserError("Les réglages doivent être envoyés sous forme d'objet JSON.")
    clean: dict[str, Any] = {}
    for key, value in values.items():
        if key not in SETTING_RULES or (allowed is not None and key not in allowed):
            raise UserError(f"Réglage inconnu : {key}.")
        clean[key] = _clean_setting(key, value)
    return clean


def _task_needs_update(before: dict, after: dict) -> bool:
    if bool(before["schedule_enabled"]) != bool(after["schedule_enabled"]):
        return True
    return bool(after["schedule_enabled"]) and any(before[k] != after[k] for k in TASK_KEYS[1:])


def _save_settings(values: Any, *, allowed: tuple[str, ...] | None = None) -> tuple[dict, Any]:
    """Validate, update the Windows task when needed (never in demo mode), then store.

    The task is applied first: if Windows refuses, nothing is saved and the error is
    shown, so the stored settings always describe the real task. Returns
    (settings, task status) — the task status is _UNSET when the task was not touched.
    """
    clean = validate_settings(values, allowed=allowed)
    with db.connection() as conn:
        before = db.get_settings(conn)
    after = {**before, **clean}
    task = _UNSET
    if not config.is_demo() and _task_needs_update(before, after):
        task = scheduler.apply_schedule(after)          # slow (PowerShell): outside any transaction
    with _writing() as conn:
        settings = db.update_settings(conn, clean)
    return settings, task


def _settings_payload(settings: dict) -> dict:
    presets = [{"key": key, "label": p["label"], "min_delay": p["min_delay"], "max_delay": p["max_delay"]}
               for key, p in config.SPEED_PRESETS.items()]
    return {"settings": settings, "speed_presets": presets, "data_dir": str(config.data_dir().resolve())}


def _schedule_payload(settings: dict, task: Any = _UNSET) -> dict:
    return {
        "supported": scheduler.is_supported(),
        "settings": {key: settings[key] for key in SCHEDULE_KEYS},
        "task": scheduler.task_status() if task is _UNSET else task,
    }


@router.get("/settings")
def get_settings() -> dict:
    with db.connection() as conn:
        return _settings_payload(db.get_settings(conn))


@router.patch("/settings")
def patch_settings(values: dict[str, Any] = Body(...)) -> dict:
    settings, _task = _save_settings(values)
    return _settings_payload(settings)


@router.get("/schedule")
def get_schedule() -> dict:
    with db.connection() as conn:
        settings = db.get_settings(conn)
    return _schedule_payload(settings)


@router.put("/schedule")
def put_schedule(values: dict[str, Any] = Body(...)) -> dict:
    settings, task = _save_settings(values, allowed=SCHEDULE_KEYS)
    return _schedule_payload(settings, task)


@router.post("/schedule/test-notification")
def test_notification() -> dict:
    return notify.send_test_notification()


@router.post("/schedule/run-now")
def schedule_run_now(request: Request) -> dict:
    """Queue now what the automatic scan would do: me + watched profiles in "Scan auto"."""
    from . import scheduled_run   # lazy: the scheduled-task entry point

    _require_session_for_job()
    with db.connection() as conn:
        targets = scheduled_run.scheduled_targets(conn, db.get_settings(conn))
    manager = _job_manager(request)
    return {"jobs": [manager.enqueue("scan", t["pk"]) for t in targets]}


# --------------------------------------------------------------------------- #
# §9.6 Avatars, data, shutdown
# --------------------------------------------------------------------------- #
@router.get("/avatar/{pk}")
def get_avatar(pk: str) -> Response:
    from . import avatars   # lazy: owns an HTTP client for Instagram's picture CDN

    content, media_type = avatars.avatar(pk)
    return Response(content, media_type=media_type, headers={"Cache-Control": AVATAR_CACHE})


def _remove_file(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        log.warning("Could not delete the temporary backup %s", path)


@router.get("/data/backup")
def data_backup() -> FileResponse:
    """A consistent copy of the database (SQLite online backup), downloaded then deleted."""
    config.ensure_dirs()
    fd, tmp = tempfile.mkstemp(prefix="sauvegarde-", suffix=".tmp", dir=str(config.data_dir()))
    os.close(fd)
    try:
        source = db.connect()
        try:
            target = sqlite3.connect(tmp)
            try:
                source.backup(target)
            finally:
                target.close()
        finally:
            source.close()
    except BaseException:
        _remove_file(tmp)
        raise
    return FileResponse(tmp, media_type="application/vnd.sqlite3",
                        filename=f"instatracker-sauvegarde-{_today()}.db",
                        background=BackgroundTask(_remove_file, tmp))


def request_shutdown(app) -> None:
    """Stop uvicorn gracefully shortly after the current response (no-op without a server, e.g. tests)."""
    app.state.shutdown_requested = True
    server = getattr(app.state, "server", None)
    if server is None:
        return

    def stop() -> None:
        server.should_exit = True

    timer = threading.Timer(SHUTDOWN_DELAY, stop)
    timer.daemon = True
    timer.start()


@router.post("/shutdown")
def shutdown(request: Request) -> dict:
    request_shutdown(request.app)
    return {"ok": True}

