"""Central configuration: paths, network constants and default settings.

Paths are exposed as functions (not constants) so that the data directory can
be switched at runtime — demo mode and tests call :func:`set_data_dir`.
"""
from __future__ import annotations

import os
from pathlib import Path

from . import __version__

APP_NAME = "InstaTracker"
VERSION = __version__

PACKAGE_DIR = Path(__file__).resolve().parent
ROOT_DIR = PACKAGE_DIR.parent
STATIC_DIR = PACKAGE_DIR / "static"

HOST = "127.0.0.1"
DEFAULT_PORT = 8765

_DEFAULT_DATA_DIR = Path(os.environ.get("INSTATRACKER_DATA", str(ROOT_DIR / "data")))
_DEMO_DATA_DIR = ROOT_DIR / "data-demo"

_data_dir: Path = _DEFAULT_DATA_DIR
_demo: bool = False
_port: int = int(os.environ.get("INSTATRACKER_PORT", str(DEFAULT_PORT)))


# --------------------------------------------------------------------------- #
# Runtime switches
# --------------------------------------------------------------------------- #
def data_dir() -> Path:
    return _data_dir


def set_data_dir(path: Path | str, *, demo: bool = False) -> None:
    global _data_dir, _demo
    _data_dir = Path(path)
    _demo = demo


def reset_data_dir() -> None:
    set_data_dir(_DEFAULT_DATA_DIR, demo=False)


def demo_data_dir() -> Path:
    return _DEMO_DATA_DIR


def is_demo() -> bool:
    return _demo


def port() -> int:
    return _port


def set_port(value: int) -> None:
    global _port
    _port = int(value)


def base_url() -> str:
    return f"http://{HOST}:{port()}"


# --------------------------------------------------------------------------- #
# Files inside the data directory
# --------------------------------------------------------------------------- #
def db_path() -> Path:
    return _data_dir / "instatracker.db"


def session_path() -> Path:
    """Instagram session (cookies + user agent). Secret: never log its content."""
    return _data_dir / "session.json"


def browser_profile_dir() -> Path:
    """Persistent browser profile used by the login window."""
    return _data_dir / "browser-profile"


def avatars_dir() -> Path:
    return _data_dir / "avatars"


def logs_dir() -> Path:
    return _data_dir / "logs"


def lock_path() -> Path:
    """Cross-process lock held while a job talks to Instagram."""
    return _data_dir / "worker.lock"


def login_result_path() -> Path:
    """Where the login helper subprocess writes the captured cookies."""
    return _data_dir / "login-result.json"


def ensure_dirs() -> None:
    for d in (_data_dir, avatars_dir(), logs_dir()):
        d.mkdir(parents=True, exist_ok=True)


# --------------------------------------------------------------------------- #
# Instagram pacing
# --------------------------------------------------------------------------- #
# Random delay (seconds) before each Instagram request, plus a longer pause
# every `burst` requests, to look like a human scrolling a list then stopping.
SPEED_PRESETS: dict[str, dict] = {
    "prudent": {"label": "Prudent", "min_delay": 2.5, "max_delay": 6.0, "burst": 8, "pause_min": 15.0, "pause_max": 35.0},
    "normal": {"label": "Normal", "min_delay": 1.2, "max_delay": 3.2, "burst": 12, "pause_min": 8.0, "pause_max": 20.0},
    "rapide": {"label": "Rapide", "min_delay": 0.6, "max_delay": 1.6, "burst": 20, "pause_min": 4.0, "pause_max": 10.0},
}

# Wait before retry #1, #2, #3 after Instagram rate-limits us; give up after that.
RATE_LIMIT_BACKOFF: tuple[int, ...] = (60, 180, 420)

# Hard safety cap per list. The app is designed for lists < 1000 entries.
MAX_LIST_SIZE = 10_000

# --------------------------------------------------------------------------- #
# User settings (stored as JSON in the `settings` table, these are defaults)
# --------------------------------------------------------------------------- #
DEFAULT_SETTINGS: dict = {
    # Scanning
    "scan_speed": "normal",                 # key of SPEED_PRESETS
    "lost_check_enabled": True,             # check whether lost accounts still exist
    "lost_check_max": 40,                   # max existence checks per scan
    # Integrity: a list is complete when pagination ended normally AND
    # fetched >= expected - max(tolerance_min, ceil(expected * tolerance_ratio))
    "integrity_tolerance_ratio": 0.02,
    "integrity_tolerance_min": 3,
    # Suspicious diff: losses > max(min, ratio * previous size) on either list
    "suspicious_loss_ratio": 0.2,
    "suspicious_loss_min": 10,
    # Lists
    "hide_verified_not_following_back": True,  # idea 2: hide verified accounts in "ne te suivent pas"
    # Analyses
    "follow_unfollow_days": 14,              # idea 3: max days between follow and unfollow
    "engagement_posts": 12,                  # idea 8: number of recent posts analysed
    # Scheduled scan (idea 7)
    "schedule_enabled": False,
    "schedule_time": "19:00",
    "schedule_random_minutes": 60,
    "schedule_include_watched": True,        # also scan watched profiles with auto_scan = 1
    "notify_enabled": True,
    "notify_only_changes": True,
    # UI
    "theme": "auto",                         # auto | light | dark
}
