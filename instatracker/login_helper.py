"""Instagram login window: a separate process driving Microsoft Edge / Google Chrome.

    python -m instatracker.login_helper --profile-dir DIR --out FILE [--mode login|open] [--timeout 600]

Started by :mod:`instatracker.login_manager`. It uses Playwright's *sync* API,
so it must never run inside the server's asyncio event loop.

The user types their password in Instagram's own page: this process only
watches the cookie jar of the window.

- ``--mode login`` opens the login page. As soon as ``sessionid`` and
  ``ds_user_id`` exist it waits 2 s, reads the cookies again and closes the window.
- ``--mode open`` opens instagram.com (e.g. to pass a security check) and keeps
  the last cookie snapshot. When the user closes the window the result is
  ``success`` if that snapshot holds a ``sessionid``, else ``cancelled``.

The result is written atomically to ``--out`` and printed as ONE JSON line on
stdout WITHOUT the cookies. Exit codes: 0 success, 2 cancelled, 3 timeout,
1 error. Cookie values are secrets: never print or log them.

Hidden flags for automated tests: ``--headless``, ``--start-url URL`` and
``--simulate-login-after SECONDS`` (injects fake Instagram cookies).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from .retry import format_duration

try:  # Playwright does not re-export it from playwright.sync_api (1.64)
    from playwright._impl._errors import TargetClosedError as _TargetClosedError
except Exception:  # pragma: no cover - Playwright missing or reorganised
    _TargetClosedError = None

IG_URL = "https://www.instagram.com"
MODES = ("login", "open")
DEFAULT_START_URLS = {
    "login": "https://www.instagram.com/accounts/login/",
    "open": "https://www.instagram.com/",
}
# Microsoft Edge, Google Chrome, then Playwright's own Chromium (if it was downloaded).
CHANNELS: tuple[str, ...] = ("msedge", "chrome", "chromium")
EXIT_CODES = {"success": 0, "error": 1, "cancelled": 2, "timeout": 3}

SESSION_COOKIE = "sessionid"
USER_ID_COOKIE = "ds_user_id"
DEFAULT_TIMEOUT = 600.0
POLL_INTERVAL = 1.0           # seconds between two reads of the cookie jar
SETTLE_DELAY = 2.0            # after login, let Instagram finish setting its cookies
LAUNCH_TIMEOUT_MS = 60_000    # then try the next browser
NAVIGATION_TIMEOUT_MS = 45_000

BROWSER_ARGS: list[str] = [
    "--disable-blink-features=AutomationControlled",  # navigator.webdriver stays false
    "--window-size=520,860",
    "--no-first-run",
    "--no-default-browser-check",
    # Without --enable-automation, Chromium shows a yellow "unsupported command-line
    # flag" bar for --disable-blink-features; --test-type hides it (Playwright's own
    # app windows do the same).
    "--test-type=",
]

SIMULATED_USER_PK = "4242424242"

MSG_SUCCESS = {
    "login": "Connexion à Instagram réussie.",
    "open": "Fenêtre fermée : session Instagram récupérée.",
}
MSG_CANCELLED = {
    "login": "Tu as fermé la fenêtre avant de terminer la connexion.",
    "open": "Fenêtre fermée : aucune session Instagram n'y était ouverte.",
}
MSG_TIMEOUT = {
    "login": "Temps écoulé : la connexion n'a pas été terminée en {duration}, la fenêtre a été fermée.",
    "open": "La fenêtre Instagram a été fermée automatiquement au bout de {duration}.",
}
MSG_NO_BROWSER = ("Impossible d'ouvrir Microsoft Edge ou Google Chrome. "
                  "Installe ou mets à jour l'un des deux, puis réessaie.")
MSG_ALREADY_OPEN = ("Une fenêtre de connexion Instagram est déjà ouverte : "
                    "termine ou ferme-la, puis réessaie.")
MSG_NO_PLAYWRIGHT = ("Le module Playwright est introuvable : "
                     "relance start.bat pour réinstaller les dépendances.")
MSG_UNEXPECTED = "La fenêtre de connexion a rencontré une erreur inattendue. Réessaie."
MSG_WRITE_FAILED = "Impossible d'enregistrer le résultat de la connexion."


@dataclass
class LoginResult:
    status: str                     # success | cancelled | timeout | error
    message: str
    browser: str | None = None      # msedge | chrome | chromium | None
    user_agent: str = ""
    cookies: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        """Content of the result file (with the cookies)."""
        return {"status": self.status, "message": self.message, "browser": self.browser,
                "user_agent": self.user_agent, "cookies": list(self.cookies)}

    def public_dict(self) -> dict:
        """What is printed on stdout: everything but the cookies."""
        data = self.to_dict()
        del data["cookies"]
        return data


class LaunchError(Exception):
    """No browser could be started. `message` is French and shown to the user."""

    def __init__(self, message: str, details: list[str] | None = None):
        super().__init__(message)
        self.message = message
        self.details = details or []


# --------------------------------------------------------------------------- #
# Diagnostics (stderr only, ASCII-safe, never any cookie)
# --------------------------------------------------------------------------- #
def _log(message: str) -> None:
    stream = sys.stderr
    if stream is None:
        return
    safe = message.encode("ascii", "backslashreplace").decode("ascii")
    try:
        stream.write(f"[login_helper] {safe}\n")
        stream.flush()
    except (OSError, ValueError):
        pass


def _short(exc: BaseException) -> str:
    lines = str(exc).strip().splitlines()
    return f"{type(exc).__name__}: {(lines[0] if lines else '')[:300]}"


# --------------------------------------------------------------------------- #
# Cookies
# --------------------------------------------------------------------------- #
def instagram_cookies(cookies: Iterable[Mapping]) -> list[dict]:
    return [dict(c) for c in cookies if str(c.get("domain", "")).endswith("instagram.com")]


def _cookie_value(cookies: Iterable[Mapping], name: str) -> str:
    for c in cookies:
        if c.get("name") == name and c.get("value"):
            return str(c["value"])
    return ""


def has_session(cookies: Iterable[Mapping]) -> bool:
    return bool(_cookie_value(cookies, SESSION_COOKIE))


def is_logged_in(cookies: list[dict]) -> bool:
    return has_session(cookies) and bool(_cookie_value(cookies, USER_ID_COOKIE))


def read_cookies(context) -> list[dict]:
    return instagram_cookies(context.cookies(IG_URL))


def simulated_cookies() -> list[dict]:
    """Fake session cookies for --simulate-login-after (automated tests only)."""
    base = {"domain": ".instagram.com", "path": "/", "secure": True, "sameSite": "Lax"}
    return [
        {**base, "name": SESSION_COOKIE, "value": f"{SIMULATED_USER_PK}%3Asimulated%3A0", "httpOnly": True},
        {**base, "name": USER_ID_COOKIE, "value": SIMULATED_USER_PK},
        {**base, "name": "csrftoken", "value": "simulated-csrftoken"},
    ]


def clear_session_cookies(context) -> None:
    """Mode login: forget a previous (maybe expired) session kept in the browser profile,
    otherwise a dead session would be "captured" again instantly, forever."""
    try:
        context.clear_cookies(name=re.compile(r"^(sessionid|ds_user_id)$"),
                              domain=re.compile(r"(^|\.)instagram\.com$"))
    except Exception as exc:
        _log(f"could not clear the previous session cookies: {_short(exc)}")


# --------------------------------------------------------------------------- #
# Window state
# --------------------------------------------------------------------------- #
_CLOSED_MARKERS = ("has been closed", "target closed", "browser closed", "connection closed",
                   "browser has disconnected")


def is_target_closed(exc: BaseException) -> bool:
    """True for the errors Playwright raises once the page/context/browser is gone."""
    if _TargetClosedError is not None and isinstance(exc, _TargetClosedError):
        return True
    text = str(exc).lower()
    return any(marker in text for marker in _CLOSED_MARKERS)


def _page_closed(page) -> bool:
    try:
        return bool(page.is_closed())
    except Exception:
        return True


class WindowWatch:
    """Notices that the user closed the login window, or that the browser died.

    The context "close" event covers the browser quitting; an empty
    ``context.pages`` (kept up to date by the pages' "close" events) covers a
    browser that keeps running in the background after its last window closed.
    Note: with the sync API, events are only delivered during a Playwright
    call, so check *after* each call (e.g. after reading the cookies).
    """

    def __init__(self, context):
        self.context_closed = False
        try:
            context.on("close", self._on_close)
        except Exception:
            pass

    def _on_close(self, *_args) -> None:
        self.context_closed = True

    def closed(self, context) -> bool:
        if self.context_closed:
            return True
        try:
            is_closed = getattr(context, "is_closed", None)
            if callable(is_closed) and is_closed():
                return True
            pages = list(context.pages)
        except Exception:
            return True
        return all(_page_closed(p) for p in pages)


def read_user_agent(context, page=None) -> str:
    """navigator.userAgent of an open page of the window ('' if none answers)."""
    candidates = [page] if page is not None else []
    try:
        candidates += [p for p in context.pages if p is not page]
    except Exception:
        pass
    for p in candidates:
        if _page_closed(p):
            continue
        try:
            ua = p.evaluate("() => navigator.userAgent")
        except Exception:
            continue
        if isinstance(ua, str) and ua:
            return ua
    return ""


# --------------------------------------------------------------------------- #
# Polling (pure logic: takes the Playwright objects, injectable clock / sleep)
# --------------------------------------------------------------------------- #
def wait_for_login(context, page, *, timeout: float = DEFAULT_TIMEOUT, mode: str = "login",
                   clock: Callable[[], float] = time.monotonic,
                   sleep: Callable[[float], None] = time.sleep,
                   poll_interval: float = POLL_INTERVAL, settle_delay: float = SETTLE_DELAY,
                   simulate_after: float | None = None, user_agent: str = "") -> LoginResult:
    """Poll the cookie jar until login (mode login), window closed, or timeout.

    `user_agent` is the value read before navigating (preferred: it is read on
    about:blank, out of Instagram's sight); it is read lazily if empty.
    The returned result has no `browser` yet (the caller knows it).
    """
    if mode not in MODES:
        raise ValueError(f"unknown mode: {mode!r}")
    watch = WindowWatch(context)
    start = clock()
    snapshot: list[dict] = []        # last cookies read while the window was surely open
    pending_simulation = simulate_after is not None
    while True:
        if pending_simulation and clock() - start >= simulate_after:
            pending_simulation = False
            _simulate_login(context)
        try:
            cookies = read_cookies(context)
        except Exception as exc:
            if not (is_target_closed(exc) or watch.closed(context)):
                raise
            return _closed_result(mode, snapshot, user_agent)
        if watch.closed(context):
            # This read may have happened after the window closed (the jar can be
            # emptied by then): keep it only if it still proves a session.
            return _closed_result(mode, _freshest(mode, cookies, snapshot), user_agent)
        snapshot = cookies
        if not user_agent:
            user_agent = read_user_agent(context, page)
        if mode == "login" and is_logged_in(cookies):
            return _finish_login(context, page, watch, cookies, user_agent,
                                 sleep=sleep, settle_delay=settle_delay)
        if clock() - start >= timeout:
            return LoginResult("timeout", MSG_TIMEOUT[mode].format(duration=format_duration(timeout)),
                               user_agent=user_agent)
        sleep(poll_interval)


def _simulate_login(context) -> None:
    try:
        context.add_cookies(simulated_cookies())
    except Exception as exc:  # window closed meanwhile: the next read notices it
        _log(f"simulated login failed: {_short(exc)}")


def _complete(mode: str, cookies: list[dict]) -> bool:
    return is_logged_in(cookies) if mode == "login" else has_session(cookies)


def _freshest(mode: str, latest: list[dict], previous: list[dict]) -> list[dict]:
    return latest if _complete(mode, latest) else previous


def _closed_result(mode: str, cookies: list[dict], user_agent: str) -> LoginResult:
    if _complete(mode, cookies):
        return LoginResult("success", MSG_SUCCESS[mode], user_agent=user_agent, cookies=cookies)
    return LoginResult("cancelled", MSG_CANCELLED[mode], user_agent=user_agent)


def _finish_login(context, page, watch: WindowWatch, cookies: list[dict], user_agent: str, *,
                  sleep: Callable[[float], None], settle_delay: float) -> LoginResult:
    sleep(settle_delay)
    try:
        later = read_cookies(context)
        if not watch.closed(context) and is_logged_in(later):
            cookies = later
    except Exception as exc:  # closed during the delay: the cookies already read are enough
        _log(f"second cookie read skipped: {_short(exc)}")
    if not user_agent:
        user_agent = read_user_agent(context, page)
    return LoginResult("success", MSG_SUCCESS["login"], user_agent=user_agent, cookies=cookies)


# --------------------------------------------------------------------------- #
# Browser
# --------------------------------------------------------------------------- #
def launch_options(headless: bool) -> dict:
    return {
        "headless": headless,
        "no_viewport": True,
        "ignore_default_args": ["--enable-automation"],
        # Keep Chromium's sandbox: Playwright adds --no-sandbox by default, which also
        # shows a yellow security warning bar in the window.
        "chromium_sandbox": True,
        "args": list(BROWSER_ARGS),
        "timeout": LAUNCH_TIMEOUT_MS,
    }


def launch_browser(chromium, profile_dir: Path | str, *, headless: bool = False,
                   channels: Iterable[str] = CHANNELS) -> tuple[Any, str]:
    """Start a persistent context with the first browser that works -> (context, channel)."""
    details: list[str] = []
    for channel in channels:
        try:
            context = chromium.launch_persistent_context(str(profile_dir), channel=channel,
                                                         **launch_options(headless))
        except Exception as exc:  # channel not installed, broken install...
            details.append(f"{channel}: {_short(exc)}")
            _log(f"cannot launch {channel}: {_short(exc)}")
            continue
        return context, channel
    raise LaunchError(MSG_NO_BROWSER, details)


def profile_in_use(profile_dir: Path | str) -> bool:
    """True while another browser uses this profile (Windows: Chromium keeps
    'lockfile' open without write sharing). A second launch would fail anyway."""
    if os.name != "nt":
        return False
    lock = Path(profile_dir) / "lockfile"
    if not lock.exists():
        return False
    try:
        with open(lock, "a"):
            pass
    except PermissionError:
        return True
    except OSError:
        return False
    return False


def first_page(context):
    for page in context.pages:
        if not _page_closed(page):
            return page
    return context.new_page()


def navigate(page, url: str) -> None:
    """Show the start page. Failures are not fatal: the window shows the browser's
    error page (the user can reload it) and the polling notices a closed window."""
    try:
        page.bring_to_front()
    except Exception:
        pass
    try:
        page.goto(url, wait_until="commit", timeout=NAVIGATION_TIMEOUT_MS)
    except Exception as exc:
        _log(f"navigation to the start page failed: {_short(exc)}")


def close_quietly(context) -> None:
    try:
        context.close()
    except Exception:
        pass


def _sync_playwright():
    from playwright.sync_api import sync_playwright

    return sync_playwright()


def run(args: argparse.Namespace, *, playwright_factory: Callable[[], Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep) -> LoginResult:
    """Open the window and wait. Never raises: problems become an 'error' result."""
    mode = args.mode
    start_url = args.start_url or DEFAULT_START_URLS[mode]
    if profile_in_use(args.profile_dir):
        return LoginResult("error", MSG_ALREADY_OPEN)
    factory = playwright_factory or _sync_playwright
    browser: str | None = None
    try:
        with factory() as pw:
            context, browser = launch_browser(pw.chromium, args.profile_dir, headless=args.headless)
            try:
                page = first_page(context)
                user_agent = read_user_agent(context, page)   # still on about:blank
                if mode == "login":
                    clear_session_cookies(context)
                navigate(page, start_url)
                result = wait_for_login(context, page, timeout=args.timeout, mode=mode, clock=clock,
                                        sleep=sleep, simulate_after=args.simulate_login_after,
                                        user_agent=user_agent)
            finally:
                close_quietly(context)
    except LaunchError as exc:
        return LoginResult("error", exc.message)
    except ImportError as exc:
        _log(f"playwright unavailable: {_short(exc)}")
        return LoginResult("error", MSG_NO_PLAYWRIGHT)
    except Exception as exc:
        _log(f"unexpected error: {_short(exc)}")
        return LoginResult("error", MSG_UNEXPECTED, browser=browser)
    result.browser = browser
    return result


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #
def write_result(path: Path | str, result: LoginResult) -> None:
    """Atomic write (temp file + rename) of the full result, cookies included."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(result.to_dict(), ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def emit(result: LoginResult) -> None:
    """The single stdout line: ASCII JSON, without the cookies."""
    stream = sys.stdout
    if stream is None:
        return
    try:
        stream.write(json.dumps(result.public_dict()) + "\n")
        stream.flush()
    except (OSError, ValueError):
        pass


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str):
        # argparse exits with 2 by default, which would read as "cancelled".
        self.print_usage(sys.stderr)
        self.exit(EXIT_CODES["error"], f"{self.prog}: error: {message}\n")


def _positive_float(value: str) -> float:
    number = float(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be > 0")
    return number


def _non_negative_float(value: str) -> float:
    number = float(value)
    if number < 0:
        raise argparse.ArgumentTypeError("must be >= 0")
    return number


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = _ArgumentParser(prog="python -m instatracker.login_helper",
                             description="Fenêtre de connexion Instagram d'InstaTracker.")
    parser.add_argument("--profile-dir", required=True, type=Path, help="profil du navigateur (persistant)")
    parser.add_argument("--out", required=True, type=Path, help="fichier résultat (JSON)")
    parser.add_argument("--mode", choices=MODES, default="login")
    parser.add_argument("--timeout", type=_positive_float, default=DEFAULT_TIMEOUT, help="secondes")
    # Hidden flags, for automated tests only.
    parser.add_argument("--headless", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--start-url", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--simulate-login-after", type=_non_negative_float, default=None,
                        help=argparse.SUPPRESS)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    result = run(args)
    try:
        write_result(args.out, result)
    except OSError as exc:
        _log(f"cannot write the result file: {_short(exc)}")
        result = LoginResult("error", MSG_WRITE_FAILED, browser=result.browser, user_agent=result.user_agent)
    emit(result)
    return EXIT_CODES.get(result.status, EXIT_CODES["error"])


if __name__ == "__main__":
    sys.exit(main())
