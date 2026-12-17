"""Server side of the Instagram login window (docs/SPEC.md §4.5).

:class:`LoginManager` spawns ``python -m instatracker.login_helper`` as a
separate process (Playwright's sync API must never run inside the server's
asyncio loop), waits for it on a daemon thread, then validates the captured
cookies with one Instagram request and stores the session.

Cookie values are secrets: they only travel through the result file (deleted
right after use) and session.json. Never log them.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable

from . import accounts, config, db, session_store, util
from .errors import Conflict, InstaTrackerError, LoginRequired, UserError
from .models import Profile, UserSummary
from .session_store import Session

log = logging.getLogger(__name__)

MODES = ("login", "open")
# Seconds the window may stay open. Passing a security check can take longer.
HELPER_TIMEOUTS = {"login": 600, "open": 900}
# Extra time granted to the helper process before it is killed: browser launch
# attempts (up to 3 x 60 s), navigation, closing.
PROCESS_GRACE = 300
STATUS_BY_EXIT_CODE = {2: "cancelled", 3: "timeout"}

RUNNING_MESSAGES = {
    "login": ("Une fenêtre Instagram s'est ouverte. Connecte-toi normalement "
              "(code 2FA compris), elle se fermera toute seule."),
    "open": "Une fenêtre Instagram s'est ouverte. Fais la vérification demandée, puis ferme la fenêtre.",
}
DEFAULT_MESSAGES = {
    "cancelled": "Connexion annulée : la fenêtre a été fermée.",
    "timeout": "Temps écoulé : la fenêtre de connexion a été fermée.",
    "error": "La connexion à Instagram a échoué. Réessaie.",
}
MSG_VALIDATING = "Connexion détectée, vérification auprès d'Instagram…"
MSG_REJECTED = "Instagram n'a pas accepté la session ouverte dans la fenêtre. Réessaie de te connecter."
MSG_VALIDATION_FAILED = "Impossible de vérifier ta connexion Instagram. Réessaie dans un instant."
MSG_SPAWN_FAILED = "Impossible d'ouvrir la fenêtre de connexion Instagram."
MSG_HELPER_FAILED = "La fenêtre de connexion s'est arrêtée de façon inattendue."
MSG_BAD_RESULT = "Résultat de connexion illisible. Réessaie."
MSG_CANCELLED_BY_APP = "Connexion annulée."
MSG_DEMO_FAILED = "La connexion de démonstration a échoué."

Runner = Callable[[list[str]], Any]   # cmd -> Popen-like (communicate, returncode, terminate, kill)


# --------------------------------------------------------------------------- #
# Helper process
# --------------------------------------------------------------------------- #
def helper_command(mode: str, *, timeout: float | None = None) -> list[str]:
    """Command line of the login window process (absolute paths: it runs in ROOT_DIR)."""
    seconds = int(timeout if timeout is not None else HELPER_TIMEOUTS[mode])
    return [sys.executable, "-m", "instatracker.login_helper",
            "--profile-dir", str(config.browser_profile_dir().resolve()),
            "--out", str(config.login_result_path().resolve()),
            "--mode", mode, "--timeout", str(seconds)]


def spawn_helper(cmd: list[str]) -> subprocess.Popen:
    """Default runner: no console window on Windows, pipes for stdout/stderr."""
    extra: dict[str, Any] = {}
    if os.name == "nt":
        extra["creationflags"] = subprocess.CREATE_NO_WINDOW
    return subprocess.Popen(cmd, cwd=str(config.ROOT_DIR), stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, **extra)


def _text(data: bytes | str | None) -> str:
    if data is None:
        return ""
    if isinstance(data, bytes):
        return data.decode("utf-8", "replace")
    return data


def _last_json_line(stdout: bytes | str | None) -> dict | None:
    for line in reversed(_text(stdout).splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        data = util.json_loads(line)
        if isinstance(data, dict) and data.get("status"):
            return data
    return None


def read_helper_result(path: Path, stdout: bytes | str | None, returncode: int | None) -> dict:
    """The result file if any; else the stdout JSON line (no cookies); else the exit code."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if isinstance(data, dict) and data.get("status"):
        return data
    line = _last_json_line(stdout)
    if line is not None:
        return line
    if returncode in STATUS_BY_EXIT_CODE:
        return {"status": STATUS_BY_EXIT_CODE[returncode], "message": None}
    message = MSG_HELPER_FAILED
    if returncode is not None:
        message = f"{MSG_HELPER_FAILED[:-1]} (code {returncode})."
    return {"status": "error", "message": message}


def _remove(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        log.warning("Cannot delete %s: %s", path.name, exc)


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #
def default_validate(session: Session) -> Profile:
    """One Instagram request: which account do these cookies belong to?"""
    from .ig_client import IGClient  # lazy: heavy, and written by another module owner
    from .pacing import Pacer

    client = IGClient(session, pacer=Pacer.instant())
    try:
        return client.current_user()
    finally:
        client.close()


def _success_message(mode: str, username: str) -> str:
    if mode == "open":
        return f"Session Instagram mise à jour pour @{username}." if username else "Session Instagram mise à jour."
    return f"Connecté à Instagram en tant que @{username}." if username else "Connecté à Instagram."


def _idle_state() -> dict:
    return {"state": "idle", "mode": None, "message": None, "started_at": None, "finished_at": None}


# --------------------------------------------------------------------------- #
# Manager
# --------------------------------------------------------------------------- #
class LoginManager:
    """Opens the login window and turns its result into a saved session.

    Thread-safe: ``state()`` may be polled by the API while a daemon thread
    waits for the window process and calls :meth:`finalize`. ``on_success``
    and ``validate`` run on that thread (never on the asyncio loop).
    """

    def __init__(self, *, demo_login: Callable[[], Session] | None = None,
                 on_success: Callable[[Session], None] | None = None,
                 validate: Callable[[Session], Profile] | None = None,
                 runner: Runner | None = None):
        self._demo_login = demo_login
        self._on_success = on_success
        self._validate = validate or default_validate
        self._runner = runner or spawn_helper
        self._lock = threading.Lock()
        self._state = _idle_state()
        self._proc: Any = None
        self._thread: threading.Thread | None = None
        self._cancel_requested = False

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #
    def state(self) -> dict:
        """LoginState: {"state", "mode", "message", "started_at", "finished_at"}."""
        with self._lock:
            return dict(self._state)

    def start(self, mode: str = "login") -> dict:
        """Open the window (mode "login", or "open" to pass a security check). Conflict if already open."""
        if mode not in MODES:
            raise UserError("Mode de connexion inconnu.")
        with self._lock:
            if self._state["state"] == "running":
                raise Conflict("Une fenêtre de connexion Instagram est déjà ouverte.")
            self._state = {"state": "running", "mode": mode, "message": RUNNING_MESSAGES[mode],
                           "started_at": util.now_iso(), "finished_at": None}
            self._cancel_requested = False
        if self._demo_login is not None:
            self._finish(*self._demo_outcome(mode))
            return self.state()
        try:
            config.ensure_dirs()
            _remove(config.login_result_path())   # never read a stale result
            proc = self._runner(helper_command(mode))
        except Exception:
            log.exception("Cannot start the login window process")
            self._finish("error", MSG_SPAWN_FAILED)
            return self.state()
        thread = threading.Thread(target=self._watch, args=(proc, mode), name="instatracker-login",
                                  daemon=True)
        with self._lock:
            self._proc = proc
            self._thread = thread
        try:
            thread.start()
        except RuntimeError:
            log.exception("Cannot start the login watcher thread")
            proc.kill()
            with self._lock:
                self._proc = None
            self._finish("error", MSG_SPAWN_FAILED)
        return self.state()

    def finalize(self, result: dict) -> None:
        """Apply the helper's result: validate + store the session on success. Always deletes the result file."""
        try:
            state, message = self._outcome(result if isinstance(result, dict) else {})
        except Exception:
            log.exception("Login finalization failed")
            state, message = "error", DEFAULT_MESSAGES["error"]
        finally:
            _remove(config.login_result_path())
        self._finish(state, message)

    def cancel(self) -> dict:
        """Close the login window if one is open (e.g. when InstaTracker quits)."""
        with self._lock:
            proc = self._proc
            if self._state["state"] != "running" or proc is None:
                return dict(self._state)
            self._cancel_requested = True
        try:
            proc.terminate()
        except Exception as exc:
            log.warning("Cannot stop the login window process: %s", exc)
        return self.state()

    def reset(self) -> dict:
        """Forget a finished attempt (e.g. after logout). No effect while running."""
        with self._lock:
            if self._state["state"] != "running":
                self._state = _idle_state()
            return dict(self._state)

    def join(self, timeout: float | None = None) -> bool:
        """Wait for the watcher thread; True when no attempt is still in progress."""
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
        return self.state()["state"] != "running"

    # ------------------------------------------------------------------ #
    # Internals
    # ------------------------------------------------------------------ #
    def _finish(self, state: str, message: str) -> None:
        with self._lock:
            self._state.update(state=state, message=message, finished_at=util.now_iso())

    def _set_message(self, message: str) -> None:
        with self._lock:
            if self._state["state"] == "running":
                self._state["message"] = message

    def _watch(self, proc: Any, mode: str) -> None:
        try:
            stdout, stderr = self._communicate(proc, mode)
            tail = _text(stderr).strip()
            if tail:  # the helper never writes cookies to stderr
                log.info("Login window process said: %s", tail[-2000:])
            result = read_helper_result(config.login_result_path(), stdout, proc.returncode)
        except Exception:
            log.exception("Waiting for the login window process failed")
            result = {"status": "error", "message": MSG_HELPER_FAILED}
        with self._lock:
            self._proc = None
            cancelled = self._cancel_requested
        if cancelled and result.get("status") != "success":
            result = {"status": "cancelled", "message": MSG_CANCELLED_BY_APP}
        self.finalize(result)

    @staticmethod
    def _communicate(proc: Any, mode: str) -> tuple[Any, Any]:
        try:
            return proc.communicate(timeout=HELPER_TIMEOUTS[mode] + PROCESS_GRACE)
        except subprocess.TimeoutExpired:
            log.warning("Login window process did not exit in time: killing it")
            proc.kill()
            try:
                return proc.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                return b"", b""

    def _outcome(self, result: dict) -> tuple[str, str]:
        status = result.get("status")
        if status == "success":
            return self._accept(result)
        if status in DEFAULT_MESSAGES:
            return status, str(result.get("message") or DEFAULT_MESSAGES[status])
        return "error", MSG_BAD_RESULT

    def _accept(self, result: dict) -> tuple[str, str]:
        mode = self.state()["mode"] or "login"
        try:
            session = session_store.from_browser_cookies(list(result.get("cookies") or []),
                                                         str(result.get("user_agent") or ""))
        except ValueError as exc:
            return "error", str(exc)
        self._set_message(MSG_VALIDATING)
        try:
            profile = self._validate(session)
        except LoginRequired:
            return "error", MSG_REJECTED
        except InstaTrackerError as exc:   # checkpoint, network, rate limit...
            return "error", exc.message
        except Exception:
            log.exception("Session validation failed")
            return "error", MSG_VALIDATION_FAILED
        self._store(session, profile)
        self._notify(session)
        return "success", _success_message(mode, profile.username)

    @staticmethod
    def _store(session: Session, profile: Profile) -> None:
        session.user_pk = str(profile.pk or session.user_pk)
        session.username = profile.username
        seen_at = util.now_iso()
        # Database first: a session without its "me" target would look connected but empty.
        with db.connection() as conn:
            accounts.upsert_profile(conn, profile, seen_at)
            accounts.ensure_target(conn, session.user_pk, is_me=True)   # a previous "me" stays watched
            accounts.update_target_from_profile(conn, profile, seen_at)  # counters of a brand-new target
        session_store.save(session)

    def _notify(self, session: Session) -> None:
        if self._on_success is None:
            return
        try:
            self._on_success(session)
        except Exception:
            log.exception("on_success callback failed")

    def _demo_outcome(self, mode: str) -> tuple[str, str]:
        """Demo mode: no window, the simulated account logs in immediately."""
        try:
            session = self._demo_login()
            session_store.save(session)
            self._ensure_demo_me(session)
        except Exception:
            log.exception("Demo login failed")
            return "error", MSG_DEMO_FAILED
        self._notify(session)
        if mode == "open":
            return "success", "Mode démo : rien à vérifier, tout est simulé."
        suffix = f" en tant que @{session.username}" if session.username else ""
        return "success", f"Mode démo : connecté{suffix}."

    @staticmethod
    def _ensure_demo_me(session: Session) -> None:
        if not session.user_pk:
            return
        with db.connection() as conn:
            if accounts.get_account(conn, session.user_pk) is None:
                accounts.upsert_users(conn, [UserSummary(pk=session.user_pk,
                                                         username=session.username or "demo")])
            accounts.ensure_target(conn, session.user_pk, is_me=True)


def logout() -> None:
    """Forget the Instagram session: session file, browser profile, leftover login result."""
    session_store.clear()
    shutil.rmtree(config.browser_profile_dir(), ignore_errors=True)
    _remove(config.login_result_path())
