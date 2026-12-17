"""Local storage of the Instagram session captured by the login window.

session.json holds the session cookie, which grants full access to the account:
it only lives in the data directory, is only ever sent to instagram.com, and
its content must never be logged.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from urllib.parse import unquote

from . import config, util

REQUIRED_COOKIE = "sessionid"


@dataclass
class Session:
    # Playwright-format cookie dicts: name, value, domain, path, expires, httpOnly, secure, sameSite
    cookies: list[dict] = field(default_factory=list)
    user_agent: str = ""
    user_pk: str = ""
    username: str = ""
    created_at: str = ""
    updated_at: str = ""
    demo: bool = False

    def cookie(self, name: str) -> str | None:
        for c in self.cookies:
            if c.get("name") == name and str(c.get("domain", "")).endswith("instagram.com"):
                return c.get("value")
        return None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Session":
        return cls(
            cookies=list(data.get("cookies") or []),
            user_agent=str(data.get("user_agent") or ""),
            user_pk=str(data.get("user_pk") or ""),
            username=str(data.get("username") or ""),
            created_at=str(data.get("created_at") or ""),
            updated_at=str(data.get("updated_at") or ""),
            demo=bool(data.get("demo", False)),
        )


def user_pk_from_cookies(cookies: list[dict]) -> str | None:
    """ds_user_id cookie, or the numeric prefix of sessionid ('123%3Aabc...')."""
    values = {c.get("name"): c.get("value") for c in cookies
              if str(c.get("domain", "")).endswith("instagram.com")}
    ds = values.get("ds_user_id")
    if ds and str(ds).isdigit():
        return str(ds)
    sid = values.get(REQUIRED_COOKIE)
    if sid:
        prefix = unquote(str(sid)).split(":", 1)[0]
        if prefix.isdigit():
            return prefix
    return None


def from_browser_cookies(cookies: list[dict], user_agent: str) -> Session:
    """Build a session from the cookies captured in the login window. Raises ValueError if not logged in."""
    ig_cookies = [c for c in cookies if str(c.get("domain", "")).endswith("instagram.com")]
    if not any(c.get("name") == REQUIRED_COOKIE and c.get("value") for c in ig_cookies):
        raise ValueError("Aucun cookie de session Instagram : la connexion n'a pas abouti.")
    pk = user_pk_from_cookies(ig_cookies)
    if not pk:
        raise ValueError("Impossible de déterminer le compte connecté à partir des cookies.")
    now = util.now_iso()
    return Session(cookies=ig_cookies, user_agent=user_agent, user_pk=pk, created_at=now, updated_at=now)


def load() -> Session | None:
    path = config.session_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, OSError):
        return None
    session = Session.from_dict(data)
    if not session.user_pk or not session.cookie(REQUIRED_COOKIE):
        return None
    return session


def save(session: Session) -> None:
    """Atomic write (temp file + rename)."""
    config.ensure_dirs()
    now = util.now_iso()
    session.created_at = session.created_at or now
    session.updated_at = now
    path = config.session_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(session.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def clear() -> None:
    try:
        config.session_path().unlink()
    except FileNotFoundError:
        pass
