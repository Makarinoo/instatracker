"""Entry point: ``python -m instatracker [--demo] [--port N] [--no-browser]`` (docs/SPEC.md §9.1).

Started by start.bat / demo.bat. The console window shows a short French
banner; closing it (or "Quitter InstaTracker" in the app) stops the server.
"""
from __future__ import annotations

import argparse
import socket
import sys
import threading
import time
import traceback
import webbrowser

import httpx

from . import config, db

DEMO_PORT = 8766
HEALTH_TIMEOUT = 1.5           # seconds for one /api/health probe
BROWSER_WAIT = 60.0            # seconds to wait for the server before giving up opening the browser
GRACEFUL_SHUTDOWN = 5          # seconds uvicorn waits for open requests when stopping


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m instatracker",
                                     description="InstaTracker : suivi local de tes abonnés Instagram.")
    parser.add_argument("--demo", action="store_true", help="mode démo : faux compte, rien n'est envoyé à Instagram")
    parser.add_argument("--port", type=int, default=None,
                        help=f"port local (défaut : {config.DEFAULT_PORT}, {DEMO_PORT} en mode démo)")
    parser.add_argument("--no-browser", action="store_true", help="ne pas ouvrir le navigateur")
    args = parser.parse_args(argv)
    if args.port is not None and not 1024 <= args.port <= 65535:
        parser.error("le port doit être un nombre entre 1024 et 65535")
    return args


def probe(port: int, timeout: float = HEALTH_TIMEOUT) -> dict | None:
    """The /api/health answer when an InstaTracker server already runs on this port, else None."""
    try:
        response = httpx.get(f"http://{config.HOST}:{port}/api/health", timeout=timeout, trust_env=False)
        data = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("app") == config.APP_NAME else None


def port_is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((config.HOST, port))
        except OSError:
            return False
    return True


def open_browser_when_ready(port: int, url: str) -> threading.Thread:
    """Open the browser as soon as the server answers /api/health (daemon thread)."""
    def wait_then_open() -> None:
        deadline = time.monotonic() + BROWSER_WAIT
        while time.monotonic() < deadline:
            if probe(port, timeout=0.5) is not None:
                webbrowser.open(url)
                return
            time.sleep(0.2)

    thread = threading.Thread(target=wait_then_open, name="instatracker-browser", daemon=True)
    thread.start()
    return thread


def _sync_schedule_in_background() -> None:
    """Re-register the daily Windows task if the folder moved or it went missing (never raises)."""
    def run() -> None:
        from . import scheduler
        try:
            with db.connection() as conn:
                settings = db.get_settings(conn)
        except Exception:
            return
        scheduler.sync_schedule(settings)

    threading.Thread(target=run, name="instatracker-schedule-sync", daemon=True).start()


def _console_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass


def _prepare_demo() -> bool:
    from . import demo

    print("Préparation de la démo : environ 45 jours d'historique simulé…", flush=True)
    try:
        stats = demo.seed(fresh=True)
    except demo.DemoError as exc:
        print(f"[ERREUR] {exc}", flush=True)
        return False
    except Exception:
        traceback.print_exc()
        print("[ERREUR] La préparation de la démo a échoué (détails ci-dessus).", flush=True)
        return False
    print(f"Démo prête en {stats['seconds']:.0f} s : {stats['scans']} scans simulés.", flush=True)
    return True


def main(argv: list[str] | None = None) -> int:
    _console_utf8()
    args = parse_args(argv)
    port = args.port or (DEMO_PORT if args.demo else config.port())
    config.set_port(port)
    url = config.base_url() + "/"

    running = probe(port)
    if running is not None:
        if bool(running.get("demo")) != args.demo:
            other = "la démo" if running.get("demo") else "InstaTracker (ton vrai compte)"
            print(f"[ERREUR] Le port {port} est déjà utilisé par {other}.\n"
                  f"Relance avec un autre port, par exemple : start.bat --port {port + 15}", flush=True)
            return 1
        print(f"InstaTracker est déjà ouvert sur {url}", flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        return 0
    if not port_is_free(port):
        print(f"[ERREUR] Le port {port} est déjà utilisé par une autre application.\n"
              f"Relance InstaTracker sur un autre port, par exemple : start.bat --port {port + 15}", flush=True)
        return 1

    if args.demo:
        config.set_data_dir(config.demo_data_dir(), demo=True)
        if not _prepare_demo():
            return 1
    db.init_db()

    import uvicorn

    from . import server

    app = server.create_app()
    uv_config = uvicorn.Config(app, host=config.HOST, port=port, log_level="warning",
                               timeout_graceful_shutdown=GRACEFUL_SHUTDOWN)
    uv_server = uvicorn.Server(uv_config)
    app.state.server = uv_server
    server.configure_logging()

    mode = " (mode démo : faux compte, rien n'est envoyé à Instagram)" if args.demo else ""
    print(f"InstaTracker tourne sur {url}{mode} — ferme cette fenêtre pour l'arrêter.", flush=True)
    if not args.demo:
        _sync_schedule_in_background()
    if not args.no_browser:
        open_browser_when_ready(port, url)
    try:
        uv_server.run()
    except KeyboardInterrupt:
        pass
    print("InstaTracker est arrêté.", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
