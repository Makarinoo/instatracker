"""FastAPI application: lifespan, security middleware, error handlers and static files (docs/SPEC.md §9.1).

Security model: the server only listens on 127.0.0.1, and every request must
name it in its ``Host`` header (DNS-rebinding protection); a cross-site
``Origin`` is refused; every ``/api/*`` call (except avatars and the health
probe, which ``<img>`` tags and launchers fetch without custom headers) must
carry ``X-InstaTracker: 1`` — a header a foreign web page cannot add without a
CORS preflight, which this server never grants.
"""
from __future__ import annotations

import logging
import mimetypes
import os
import threading
import time
import traceback
from contextlib import asynccontextmanager
from typing import Any, Callable, Mapping

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.staticfiles import NotModifiedResponse, StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import api, config, db
from .errors import InstaTrackerError
from .jobs import JobManager
from .login_manager import LoginManager

log = logging.getLogger(__name__)

# Some Windows registries map .js to text/plain, which browsers refuse for ES modules.
for _type, _ext in (("text/javascript", ".js"), ("text/javascript", ".mjs"), ("text/css", ".css"),
                    ("image/svg+xml", ".svg"), ("text/html", ".html"), ("application/json", ".json")):
    mimetypes.add_type(_type, _ext)

NO_CACHE = {"Cache-Control": "no-cache"}
INTERNAL_MESSAGE = "Erreur interne du serveur."
LOG_FILE = "server.log"
LOG_MAX_BYTES = 1_000_000
# Nothing is ever sent anywhere: FastAPI's built-in OpenTelemetry support stays off
# whatever the environment variables say.
NO_TELEMETRY: dict[str, Any] = {"tracing": False, "metrics": False, "logs": False, "operation_spans": False,
                                "auto_configure": False}
SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),                              # no clickjacking from another site
    ("Content-Security-Policy", "frame-ancestors 'none'"),
    ("Referrer-Policy", "no-referrer"),
)
HTTP_MESSAGES = {
    400: "Requête invalide.",
    401: "Accès refusé.",
    404: "Adresse inconnue : cette page n'existe pas dans InstaTracker.",
    405: "Méthode non autorisée pour cette adresse.",
    413: "Fichier trop volumineux.",
}
FORBIDDEN_HOST = ("Accès refusé : InstaTracker n'accepte que les connexions venant de cet ordinateur "
                  "(adresse 127.0.0.1).")
FORBIDDEN_ORIGIN = "Accès refusé : cette requête vient d'un autre site."
FORBIDDEN_HEADER = "Accès refusé : en-tête X-InstaTracker manquant."


# --------------------------------------------------------------------------- #
# Logging (data/logs/server.log). Never log cookies or session content.
# --------------------------------------------------------------------------- #
_log_lock = threading.Lock()


def append_log(text: str) -> None:
    """Append to data/logs/server.log (rotated at 1 MB). Never raises."""
    try:
        path = config.logs_dir() / LOG_FILE
        with _log_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size > LOG_MAX_BYTES:
                os.replace(path, path.with_name(LOG_FILE + ".1"))
            with open(path, "a", encoding="utf-8") as f:
                f.write(text)
    except Exception:
        pass


def log_exception(where: str, exc: BaseException) -> None:
    """Traceback of an unexpected error -> server.log; one short line on the console logger."""
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    append_log(f"{stamp} ERROR {where}\n" + "".join(traceback.format_exception(exc)))
    log.error("Erreur interne (%s) — détails dans %s", where, config.logs_dir() / LOG_FILE)


class ServerLogHandler(logging.Handler):
    """logging handler writing to server.log through :func:`append_log` (one writer, one lock)."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            append_log(self.format(record) + "\n")
        except Exception:
            self.handleError(record)


class _ConsoleFormatter(logging.Formatter):
    """One short line per problem on the console (tracebacks only go to server.log)."""

    def format(self, record: logging.LogRecord) -> str:
        return f"[{record.levelname}] {record.getMessage()}"


def configure_logging(*, console: bool = True) -> None:
    """Server process logging: INFO+ of InstaTracker and uvicorn problems -> server.log; errors -> console."""
    file_handler = ServerLogHandler(level=logging.INFO)
    file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s",
                                                "%Y-%m-%d %H:%M:%S"))
    package = logging.getLogger("instatracker")
    package.setLevel(logging.INFO)
    package.addHandler(file_handler)
    logging.getLogger("uvicorn.error").addHandler(file_handler)
    if console:
        stream = logging.StreamHandler()
        stream.setLevel(logging.ERROR)
        stream.setFormatter(_ConsoleFormatter())
        package.addHandler(stream)


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #
def error_response(status: int, kind: str, message: str, headers: Mapping[str, str] | None = None) -> JSONResponse:
    return JSONResponse({"error": {"kind": kind, "message": message}}, status_code=status,
                        headers=dict(headers) if headers else None)


def validation_message(errors: list[Mapping[str, Any]]) -> str:
    """French explanation of the first FastAPI/pydantic validation error."""
    if not errors:
        return HTTP_MESSAGES[400]
    err = errors[0]
    kind = str(err.get("type") or "")
    parts = [str(p) for p in err.get("loc", ()) if p not in ("body", "query", "path", "header", "cookie")]
    name = ".".join(parts)
    if kind == "json_invalid":
        return "Le contenu envoyé n'est pas un JSON valide."
    if kind == "missing":
        if name == "file":
            return "Aucun fichier reçu : choisis le fichier .zip (ou .json) de ton export Instagram."
        return f"Paramètre manquant : {name}." if name else "Le contenu de la requête est manquant."
    if kind == "extra_forbidden":
        return f"Champ inconnu : {name}."
    if kind.startswith("int") or kind.startswith("float"):
        return f"« {name} » doit être un nombre entier." if kind.startswith("int") else f"« {name} » doit être un nombre."
    if kind.startswith("bool"):
        return f"« {name} » doit valoir true ou false."
    if kind.startswith("string"):
        return f"« {name} » doit être un texte."
    if kind in ("dict_type", "model_type", "model_attributes_type"):
        return "Le contenu envoyé doit être un objet JSON."
    return f"Paramètre invalide : {name}." if name else HTTP_MESSAGES[400]


async def _instatracker_error(request: Request, exc: InstaTrackerError) -> JSONResponse:
    if exc.http_status >= 500 and exc.detail:
        append_log(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {exc.kind} {request.method} {request.url.path}: "
                   f"{exc.detail}\n")
    return error_response(exc.http_status, exc.kind, exc.message)


async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    return error_response(400, "invalid", validation_message(list(exc.errors())))


async def _http_error(request: Request, exc: StarletteHTTPException) -> Response:
    message = HTTP_MESSAGES.get(exc.status_code, f"Erreur {exc.status_code}.")
    return error_response(exc.status_code, "http", message, getattr(exc, "headers", None))


# --------------------------------------------------------------------------- #
# Middlewares (pure ASGI)
# --------------------------------------------------------------------------- #
def _is_exempt(method: str, path: str) -> bool:
    """Calls that may come without X-InstaTracker: <img> avatars and the launcher's health probe."""
    return method in ("GET", "HEAD") and (path.startswith("/api/avatar/") or path == "/api/health")


def check_request(method: str, path: str, headers: Mapping[str, str], port: int) -> str | None:
    """French refusal message, or None when the request may go through (docs/SPEC.md §9.1)."""
    allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
    host = (headers.get("host") or "").strip().lower()
    if host not in allowed:
        return FORBIDDEN_HOST
    origin = headers.get("origin")
    if origin is not None and origin.strip().lower() not in {f"http://{h}" for h in allowed}:
        return FORBIDDEN_ORIGIN
    if (path == "/api" or path.startswith("/api/")) and not _is_exempt(method, path):
        if (headers.get("x-instatracker") or "").strip() != "1":
            return FORBIDDEN_HEADER
    return None


class SecurityMiddleware:
    """Host / Origin / X-InstaTracker checks on every HTTP request + defensive response headers."""

    def __init__(self, app: ASGIApp, port: Callable[[], int] = config.port):
        self.app = app
        self._port = port

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS:
                    if name not in headers:
                        headers.append(name, value)
            await send(message)

        refusal = check_request(scope["method"], scope["path"], Headers(scope=scope), self._port())
        if refusal is not None:
            await error_response(403, "forbidden", refusal)(scope, receive, send_with_headers)
            return
        await self.app(scope, receive, send_with_headers)


class CatchAllMiddleware:
    """Unexpected exceptions -> 500 {"error": {"kind": "internal"}} + traceback in server.log.

    Sits inside the user middlewares, so Starlette's ServerErrorMiddleware never sees
    (nor re-raises) them: the console only shows one short line.
    """

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, tracking_send)
        except Exception as exc:
            log_exception(f"{scope.get('method')} {scope.get('path')}", exc)
            if started:
                raise
            await error_response(500, "internal", INTERNAL_MESSAGE)(scope, receive, send)


# --------------------------------------------------------------------------- #
# Static files
# --------------------------------------------------------------------------- #
class NoCacheStaticFiles(StaticFiles):
    """StaticFiles answering with ``Cache-Control: no-cache`` (always revalidated: updates show at once)."""

    def file_response(self, full_path, stat_result, scope: Scope, status_code: int = 200) -> Response:
        response = FileResponse(full_path, status_code=status_code, stat_result=stat_result, headers=NO_CACHE)
        if self.is_not_modified(response.headers, Headers(scope=scope)):
            return NotModifiedResponse(response.headers)
        return response


# --------------------------------------------------------------------------- #
# Application
# --------------------------------------------------------------------------- #
def _default_job_manager(demo_mode: bool) -> JobManager:
    if demo_mode:
        from . import demo
        return JobManager(client_factory=demo.client_factory)
    return JobManager()


def _default_login_manager(demo_mode: bool) -> LoginManager:
    if demo_mode:
        from . import demo
        return LoginManager(demo_login=demo.demo_login, validate=demo.validate)
    return LoginManager()


def _default_ig_client_factory(demo_mode: bool) -> Callable[[Any], Any]:
    if demo_mode:
        from . import demo
        return demo.one_off_client
    return api.default_ig_client


def _stop_services(job_manager: JobManager, login_manager: LoginManager) -> None:
    try:
        job_manager.stop()
    except Exception as exc:
        log_exception("arrêt des tâches", exc)
    try:
        login_manager.cancel()    # never leave a login window behind
    except Exception as exc:
        log_exception("fermeture de la fenêtre de connexion", exc)


def create_app(*, job_manager: JobManager | None = None, login_manager: LoginManager | None = None,
               ig_client_factory: Callable[[Any], Any] | None = None) -> FastAPI:
    """The InstaTracker web app. Defaults follow config.is_demo() at creation time.

    ig_client_factory(session) builds the client of the API's single Instagram
    lookups (default: IGClient with no pacing delay; the fake world in demo mode).
    __main__ stores the uvicorn.Server in ``app.state.server`` for POST /api/shutdown.
    """
    demo_mode = config.is_demo()
    job_manager = job_manager if job_manager is not None else _default_job_manager(demo_mode)
    login_manager = login_manager if login_manager is not None else _default_login_manager(demo_mode)
    ig_client_factory = ig_client_factory or _default_ig_client_factory(demo_mode)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db.init_db()
        job_manager.start()
        try:
            yield
        finally:
            _stop_services(job_manager, login_manager)

    app = FastAPI(title=config.APP_NAME, version=config.VERSION, lifespan=lifespan, docs_url=None,
                  redoc_url=None, openapi_url=None, telemetry=NO_TELEMETRY)
    app.state.job_manager = job_manager
    app.state.login_manager = login_manager
    app.state.ig_client_factory = ig_client_factory
    app.state.server = None
    app.state.shutdown_requested = False

    app.add_middleware(CatchAllMiddleware)
    app.add_middleware(SecurityMiddleware)          # added last = outermost: checks run first
    app.add_exception_handler(InstaTrackerError, _instatracker_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(StarletteHTTPException, _http_error)

    app.include_router(api.router)
    app.mount("/static", NoCacheStaticFiles(directory=config.STATIC_DIR), name="static")

    def index() -> FileResponse:
        return FileResponse(config.STATIC_DIR / "index.html", headers=NO_CACHE)

    app.add_api_route("/", index, methods=["GET", "HEAD"], include_in_schema=False)
    return app
