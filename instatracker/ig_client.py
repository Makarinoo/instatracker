"""Read-only client for the instagram.com web API, authenticated with the browser session.

Design (docs/INSTAGRAM_API.md explains every choice, with sources and dates):

- every Instagram-specific value — paths, GraphQL doc_ids, header values, error
  texts — lives in the ENDPOINTS section below; ``fake_instagram.py`` serves
  exactly the same values;
- ``self.pacer.wait()`` runs before EVERY HTTP request;
- each public method performs one request, except the documented chains
  (username -> id -> profile) and the fallbacks tried when Instagram answers a
  request like a removed route (``_Unavailable``): a broken strategy is
  remembered for the lifetime of the client, so it costs one request per job;
- every failure is turned into an ``errors.IGError`` subclass; technical
  details never contain cookies, headers or full URLs.
"""
from __future__ import annotations

import json
import logging
import random
import re
import string
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Any, Mapping
from urllib.parse import urljoin, urlsplit

import httpx

from . import util
from .errors import (CheckpointRequired, IGError, LoginRequired, NetworkError, NotFound, PrivateProfile,
                     RateLimited, UnexpectedResponse)
from .models import CommentPage, MediaItem, MediaPage, Profile, UserPage, UserSummary
from .pacing import Pacer
from .session_store import Session

log = logging.getLogger(__name__)
# httpx logs every request URL at INFO level; keep ids and cursors out of the logs.
logging.getLogger("httpx").setLevel(logging.WARNING)

# =========================================================================== #
# ENDPOINTS — every Instagram-specific value. Keep in sync with
# docs/INSTAGRAM_API.md (sources, confidence, how to update a value).
# =========================================================================== #
BASE_URL = "https://www.instagram.com"
COOKIE_DOMAIN = ".instagram.com"

# Public identifiers sent by the instagram.com web client on its API calls.
IG_APP_ID = "936619743392459"            # X-IG-App-ID
ASBD_ID = "359341"                        # X-ASBD-ID (was 129477 until October 2026)
DEFAULT_WWW_CLAIM = "0"                   # X-IG-WWW-Claim until Instagram sends x-ig-set-www-claim
ACCEPT_LANGUAGE = "fr-FR,fr;q=0.9,en-US;q=0.8,en;q=0.7"
DEFAULT_USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                      "Chrome/142.0.0.0 Safari/537.36 Edg/142.0.0.0")   # only if the session has none

# REST endpoints (GET, JSON answers).
FOLLOWERS_PATH = "/api/v1/friendships/{user_id}/followers/"
FOLLOWING_PATH = "/api/v1/friendships/{user_id}/following/"
LIST_PAGE_SIZE = 25                       # `count`: the web client asks 12, Instagram serves ~25 at most
LIST_PARAMS = {"search_surface": "follow_list_page"}
USER_INFO_PATH = "/api/v1/users/{user_id}/info/"      # fallback of PROFILE_QUERY (often 429 for web sessions)
WEB_FORM_DATA_PATH = "/api/v1/accounts/edit/web_form_data/"   # logged-in account: username, name (verified 2026-11-09)
TOPSEARCH_PATH = "/web/search/topsearch/"              # legacy fallback of SEARCH_QUERY (404 on 2026-11-09)
# Username -> id. The web client asks the route definition of /{username}/ when it opens a
# profile; the profile HTML page carries the same ids (both verified 2026-11-09).
ROUTE_DEFINITIONS_PATH = "/ajax/bulk-route-definitions/"
PROFILE_PAGE_PATH = "/{username}/"
PAGE_ID_RE = re.compile(r'page_id\\?"\s*:\s*\\?"profilePage_(\d+)')
PROFILE_ID_RE = re.compile(r'profile_id\\?"\s*:\s*\\?"(\d+)')
TOPSEARCH_PARAMS = {"context": "blended", "include_reel": "false"}
FEED_PATH = "/api/v1/feed/user/{user_id}/"             # fallback of POSTS_QUERY
MEDIA_PAGE_SIZE = 12
LIKERS_PATH = "/api/v1/media/{media_id}/likers/"
COMMENTS_PATH = "/api/v1/media/{media_id}/comments/"
COMMENTS_PARAMS = {"can_support_threading": "true", "permalink_enabled": "false"}
HOME_PATH = "/"                                        # HTML page carrying the fb_dtsg / lsd tokens

# GraphQL persisted queries (POST, form-encoded). Instagram rotates doc_ids when
# it deploys its web client: each query lists the known ids, newest first.
GRAPHQL_QUERY_PATH = "/graphql/query"     # read queries; needs the page tokens too (else an HTML page, verified 2026-11-09)
GRAPHQL_WEB_PATH = "/api/graphql"         # Relay endpoint, also needs the page tokens (fb_dtsg, lsd)


@dataclass(frozen=True)
class GraphQLQuery:
    key: str                  # internal name (logs, fake routing)
    friendly_name: str        # fb_api_req_friendly_name / X-FB-Friendly-Name ("" = not sent)
    doc_ids: tuple[str, ...]  # newest first
    root: str                 # key under "data" holding the result
    path: str = GRAPHQL_QUERY_PATH


PROFILE_QUERY = GraphQLQuery(key="profile", friendly_name="PolarisProfilePageContentQuery",
                             doc_ids=("28036671149327607", "27937681195819736"), root="user")
SEARCH_QUERY = GraphQLQuery(key="search", friendly_name="", doc_ids=("26347858941511777",),
                            root="xdt_api__v1__fbsearch__non_profiled_serp")
POSTS_QUERY = GraphQLQuery(key="posts", friendly_name="PolarisProfilePostsTabContentQuery_connection",
                           doc_ids=("29104886249145907",),
                           root="xdt_api__v1__feed__user_timeline_graphql_connection", path=GRAPHQL_WEB_PATH)
GRAPHQL_QUERIES = (PROFILE_QUERY, SEARCH_QUERY, POSTS_QUERY)

PROFILE_VARIABLES: dict[str, Any] = {             # + "id"
    "enable_integrity_filters": True,
    "render_surface": "PROFILE",
    "__relay_internal__pv__PolarisCannesGuardianExperienceEnabledrelayprovider": True,
    "__relay_internal__pv__PolarisCASB976ProfileEnabledrelayprovider": False,
    "__relay_internal__pv__PolarisWebSchoolsEnabledrelayprovider": False,
    "__relay_internal__pv__PolarisRepostsConsumptionEnabledrelayprovider": False,
    "__relay_internal__pv__PolarisShortDramaEnabledrelayprovider": False,
}
POSTS_VARIABLES: dict[str, Any] = {               # + "username"; next pages: + "after", "before", "last"
    "data": {"count": MEDIA_PAGE_SIZE, "include_reel_media_seen_timestamp": True,
             "include_relationship_info": True, "latest_besties_reel_media": True, "latest_reel_media": True},
    "first": MEDIA_PAGE_SIZE,
    "include_multi_captions": True,
    "__relay_internal__pv__PolarisMultiCaptionCarouselEnabledrelayprovider": True,
    "__relay_internal__pv__PolarisShortDramaEnabledrelayprovider": True,
    "__relay_internal__pv__PolarisSEOIsCrawlerrelayprovider": False,
    "__relay_internal__pv__PolarisThreadsStyleCommentsEnabledrelayprovider": False,
    "__relay_internal__pv__PolarisReelsRecoDebugOverlayEnabledrelayprovider": False,
}

# Tokens embedded in the logged-in home page, required by GRAPHQL_WEB_PATH.
FB_DTSG_RE = re.compile(r'"DTSGInitialData",\[\],\{[^{}]*"token":"([^"]+)"')
LSD_RE = re.compile(r'"LSD",\[\],\{[^{}]*"token":"([^"]+)"')
AV_RE = re.compile(r'"IG_USER_EIMU":"?(\d+)')
JS_GUARD = "for (;;);"                    # anti-hijacking prefix of some web API answers

# Redirect targets (path prefixes of the Location header).
LOGIN_REDIRECTS = ("/accounts/login", "/accounts/logout", "/accounts/onetap")
CHECKPOINT_REDIRECTS = ("/challenge", "/checkpoint", "/accounts/suspended", "/accounts/disabled")

# Error texts, matched case-insensitively in "message" / "error_type" / GraphQL errors.
CHECKPOINT_MESSAGES = ("checkpoint_required", "challenge_required")
LOGIN_MESSAGES = ("login_required",)
RATE_LIMIT_MESSAGES = ("please wait a few minutes", "feedback_required", "rate limit", "try again later")
PRIVATE_MESSAGES = ("not authorized to view user",)
NOT_FOUND_MESSAGES = ("user not found", "unable to fetch", "invalid target user", "media not found",
                      "media is unavailable", "has been deleted")
GRAPHQL_RATE_LIMIT_CODES = frozenset({1675004})          # "Rate limit exceeded"
FB_NOT_LOGGED_IN_CODES = frozenset({1357001})             # {"error": 1357001} envelope
FB_BAD_TOKEN_CODES = frozenset({1357004, 1357005})        # stale fb_dtsg / lsd
# =========================================================================== #

USERNAME_RE = re.compile(r"[a-z0-9._]{1,30}")
MEDIA_ID_RE = re.compile(r"\d+(?:_\d+)?")
_GQL_CURSOR = "g:"      # medias_page cursor prefixes: GraphQL end_cursor / REST next_max_id
_REST_CURSOR = "r:"
_MIN_CURSOR = "min:"    # media_comments_page cursor prefixes: min_id / max_id parameter
_MAX_CURSOR = "max:"


class _Unavailable(Exception):
    """Instagram answered like a removed route (HTML app shell, unknown GraphQL query...).

    Internal: methods with a fallback catch it, the others turn it into
    UnexpectedResponse. ``endpoint_level`` is False when only this GraphQL
    doc_id is refused (another doc_id of the same query may still work).
    """

    def __init__(self, endpoint: str, status: int, reason: str, *, endpoint_level: bool = True):
        super().__init__(f"{endpoint} HTTP {status}: {reason}")
        self.status = status
        self.endpoint_level = endpoint_level

    def to_error(self) -> UnexpectedResponse:
        return UnexpectedResponse(status=self.status or None, detail=str(self))


class IGClient:
    """Read-only Instagram web client bound to one browser session (one instance per job)."""

    def __init__(self, session: Session, *, pacer: Pacer | None = None,
                 transport: httpx.BaseTransport | None = None, timeout: float = 20.0):
        self.session = session
        self.pacer = pacer if pacer is not None else Pacer("normal")
        self._cookies_in = [dict(c) for c in session.cookies if _is_ig_domain(c.get("domain"))]
        self._had_session_cookie = any(c.get("name") == "sessionid" and c.get("value") for c in self._cookies_in)
        self._http = httpx.Client(
            base_url=BASE_URL, transport=transport, timeout=timeout, follow_redirects=False,
            cookies=_jar_from(self._cookies_in),
            headers={"User-Agent": session.user_agent or DEFAULT_USER_AGENT, "Accept-Language": ACCEPT_LANGUAGE},
        )
        self._www_claim = DEFAULT_WWW_CLAIM
        self._web_session_id = _new_web_session_id()
        self._working: set[str] = set()         # endpoint families that answered JSON (later HTML = throttling)
        self._doc_index: dict[str, int] = {}    # GraphQL query key -> index of the doc_id that works
        self._dead: set[str] = set()            # GraphQL query keys unavailable for this client
        self._tokens: dict[str, str] | None = None
        self._usernames: dict[str, str] = {}    # pk -> username (the posts query needs the username)

    # ------------------------------------------------------------------ #
    # Profiles
    # ------------------------------------------------------------------ #
    def current_user(self) -> Profile:
        """The logged-in account: profile_by_pk(ds_user_id) — 1 request (2 with the fallback)."""
        pk = self._viewer_pk()
        if not pk:
            raise LoginRequired(detail="current_user: no account id in the cookies")
        try:
            return self.profile_by_pk(pk)
        except NotFound:
            raise LoginRequired(detail="current_user: the session account was not found") from None
        except UnexpectedResponse as exc:
            log.warning("Profile of the logged-in account unavailable (%s): using the settings form.", exc.detail)
            return self._current_user_from_form(pk)

    def _current_user_from_form(self, pk: str) -> Profile:
        """Username and name of the logged-in account from the account settings form (no counters)."""
        payload = self._get(WEB_FORM_DATA_PATH, "web_form_data")
        form = payload.get("form_data")
        username = str(form.get("username") or "").strip().lower() if isinstance(form, Mapping) else ""
        if not USERNAME_RE.fullmatch(username):
            raise UnexpectedResponse(detail="web_form_data: no username")
        self._usernames[pk] = username
        return Profile(pk=pk, username=username, full_name=_text(form.get("first_name")),
                       biography=_text(form.get("biography")))

    def profile_by_username(self, username: str) -> Profile:
        """Full profile by username: the route definition of /{username}/ gives the id (1 request,
        the profile page as fallback), then profile_by_pk (1 request). The one-request
        web_profile_info endpoint and the search endpoints were retired in 2026."""
        name = util.normalize_username(username)
        if not USERNAME_RE.fullmatch(name):
            raise NotFound(detail="invalid username")
        profile = self.profile_by_pk(self._resolve_username(name))
        if profile.username.lower() != name:
            raise NotFound(detail="the id found belongs to another username")
        return profile

    def profile_by_pk(self, pk: str) -> Profile:
        """Full profile by numeric id: PolarisProfilePageContentQuery (1 request); when that query
        is unavailable, /api/v1/users/{pk}/info/ (2nd request, without relationship flags)."""
        user_id = _clean_id(pk)
        try:
            user = self._graphql(PROFILE_QUERY, {**PROFILE_VARIABLES, "id": user_id}, referer=f"{BASE_URL}/")
        except _Unavailable as exc:
            log.warning("Profile query unavailable (%s): falling back to users/info.", exc)
            try:
                return self._profile_from_user_info(user_id)
            except RateLimited as limited:
                # users/info answers 429 to web sessions even when nothing is throttled: after a
                # failed profile query this means "Instagram changed", not "wait a few minutes".
                raise UnexpectedResponse(status=limited.status,
                                         detail=f"profile unavailable ({exc}); user_info refused") from None
        if user is None:
            raise NotFound(detail="graphql:profile: user is null")
        return self._profile(user, "graphql:profile", user_id)

    def _profile_from_user_info(self, user_id: str) -> Profile:
        payload = self._get(USER_INFO_PATH.format(user_id=user_id), "user_info")
        return self._profile(payload.get("user"), "user_info", user_id)

    def _profile(self, raw: Any, endpoint: str, expected_pk: str | None) -> Profile:
        profile = _parse_profile(raw, expected_pk)
        if profile is None:
            raise UnexpectedResponse(detail=f"{endpoint}: unreadable profile")
        if expected_pk and profile.pk != expected_pk:
            raise UnexpectedResponse(detail=f"{endpoint}: Instagram returned another account")
        self._usernames[profile.pk] = profile.username
        return profile

    def _resolve_username(self, name: str) -> str:
        """Username -> id. The first strategy that answers decides (an answer without any id means
        "no such account"); the legacy searches are only tried when both are unavailable."""
        for strategy in (self._id_from_route_definitions, self._id_from_profile_page):
            try:
                pk = strategy(name)
            except _Unavailable as exc:
                log.warning("Username lookup unavailable (%s).", exc)
                continue
            if pk is None:
                raise NotFound(detail="no account with this username")
            return pk
        return self._resolve_username_by_search(name)

    def _id_from_route_definitions(self, name: str) -> str | None:
        endpoint = "route_definitions"
        for attempt in range(2):
            tokens = self._page_tokens()
            form = {"route_urls[0]": PROFILE_PAGE_PATH.format(username=name), **_web_form(tokens, self._viewer_pk())}
            resp = self._send("POST", ROUTE_DEFINITIONS_PATH, endpoint, data=form,
                              headers={"X-FB-LSD": tokens["lsd"], "Referer": f"{BASE_URL}/"})
            status = resp.status_code
            if 300 <= status < 400:
                raise self._redirect_error(resp, endpoint)
            if status == 429:
                raise RateLimited(retry_after=_retry_after(resp), status=status, detail=f"{endpoint} HTTP 429")
            if status >= 500:
                raise NetworkError(status=status, detail=f"{endpoint} HTTP {status}")
            payload = _decode_json(resp)
            if status != 200 or not isinstance(payload, Mapping):
                raise _Unavailable(endpoint, status, "not a route payload")
            code = payload.get("error")
            if isinstance(code, int) and not isinstance(code, bool):
                if code in FB_NOT_LOGGED_IN_CODES:
                    raise LoginRequired(detail=f"{endpoint}: error {code}")
                if code in FB_BAD_TOKEN_CODES and attempt == 0:
                    self._tokens = None
                    continue
                raise _Unavailable(endpoint, status, f"error {code}")
            return _single_profile_id(resp.text, endpoint)
        raise _Unavailable(endpoint, 200, "page tokens refused")

    def _id_from_profile_page(self, name: str) -> str | None:
        endpoint = "profile_page"
        resp = self._send("GET", PROFILE_PAGE_PATH.format(username=name), endpoint, navigation=True)
        status = resp.status_code
        if 300 <= status < 400:
            raise self._redirect_error(resp, endpoint)
        if status == 429:
            raise RateLimited(retry_after=_retry_after(resp), status=status, detail=f"{endpoint} HTTP 429")
        if status == 404:
            return None                          # Instagram's "Page introuvable"
        if status >= 500:
            raise NetworkError(status=status, detail=f"{endpoint} HTTP {status}")
        if status != 200:
            raise _Unavailable(endpoint, status, "unexpected status")
        return _single_profile_id(resp.text, endpoint)

    def _resolve_username_by_search(self, name: str) -> str:
        try:
            found = self._graphql(SEARCH_QUERY, {"hasQuery": True, "query": name}, referer=f"{BASE_URL}/")
        except _Unavailable as exc:
            log.warning("Search query unavailable (%s): falling back to topsearch.", exc)
            payload = self._get(TOPSEARCH_PATH, "topsearch", params={**TOPSEARCH_PARAMS, "query": name})
            users = payload.get("users")
            pk = _exact_match(users if isinstance(users, list) else [], name, nested=True)
        else:
            users = found.get("users") if isinstance(found, Mapping) else None
            pk = _exact_match(users if isinstance(users, list) else [], name, nested=False)
        if pk is None:
            raise NotFound(detail="search: no account with this exact username")
        return pk

    def _viewer_pk(self) -> str | None:
        for value in (self._cookie("ds_user_id"), self.session.user_pk):
            if value and str(value).isdigit():
                return str(value)
        sessionid = self._cookie("sessionid") or ""
        prefix = sessionid.replace("%3A", ":").split(":", 1)[0]
        return prefix if prefix.isdigit() else None

    # ------------------------------------------------------------------ #
    # Followers / following
    # ------------------------------------------------------------------ #
    def followers_page(self, user_pk: str, cursor: str | None = None) -> UserPage:
        return self._list_page(FOLLOWERS_PATH, "followers", user_pk, cursor)

    def following_page(self, user_pk: str, cursor: str | None = None) -> UserPage:
        return self._list_page(FOLLOWING_PATH, "following", user_pk, cursor)

    def search_in_list(self, user_pk: str, which: str, query: str) -> list[UserSummary]:
        """Accounts of user_pk's followers/following list matching `query` — Instagram's own search
        inside the list (one request, one page of at most ~25 matches, username or name). Used to
        confirm that an account missing from a shuffled list is really gone (verified 2026-11-09)."""
        if which not in ("followers", "following"):
            raise ValueError(f"unknown list: {which}")
        template = FOLLOWERS_PATH if which == "followers" else FOLLOWING_PATH
        params = {"count": str(LIST_PAGE_SIZE), **LIST_PARAMS, "query": query}
        payload = self._get(template.format(user_id=_clean_id(user_pk)), which, params=params)
        raw = payload.get("users")
        if not isinstance(raw, list):
            raise UnexpectedResponse(detail=f"{which}: no users list")
        return [summary for summary in (_user_summary(item) for item in raw) if summary is not None]

    def _list_page(self, template: str, endpoint: str, user_pk: str, cursor: str | None) -> UserPage:
        params = {"count": str(LIST_PAGE_SIZE), **LIST_PARAMS}
        if cursor:
            params["max_id"] = cursor
        payload = self._get(template.format(user_id=_clean_id(user_pk)), endpoint, params=params)
        raw = payload.get("users")
        if not isinstance(raw, list):
            raise UnexpectedResponse(detail=f"{endpoint}: no users list")
        users: list[UserSummary] = []
        for item in raw:
            summary = _user_summary(item)
            if summary is None:     # never drop an account silently: it would look like an unfollow
                raise UnexpectedResponse(detail=f"{endpoint}: account without id or username")
            users.append(summary)
        return UserPage(users=users, next_cursor=_next_list_cursor(payload))

    # ------------------------------------------------------------------ #
    # Posts, likers, comments
    # ------------------------------------------------------------------ #
    def medias_page(self, user_pk: str, cursor: str | None = None) -> MediaPage:
        """One page of posts, newest first: the web posts query (needs the profile's username — one
        profile request when unknown — and the home-page tokens — one request per client); falls
        back to the REST feed when the query is unavailable."""
        user_id = _clean_id(user_pk)
        if cursor and cursor.startswith(_REST_CURSOR):
            return self._medias_rest(user_id, cursor[len(_REST_CURSOR):])
        after = cursor[len(_GQL_CURSOR):] if cursor and cursor.startswith(_GQL_CURSOR) else cursor
        try:
            return self._medias_graphql(user_id, after)
        except _Unavailable as exc:
            if after:                       # cursors of one strategy mean nothing to the other
                raise exc.to_error() from None
            log.warning("Posts query unavailable (%s): falling back to feed/user.", exc)
            return self._medias_rest(user_id, None)

    def _medias_graphql(self, user_id: str, after: str | None) -> MediaPage:
        username = self._username_for(user_id)
        variables: dict[str, Any] = {**POSTS_VARIABLES, "username": username}
        if after:
            variables.update(after=after, before=None, first=MEDIA_PAGE_SIZE, last=None)
        conn = self._graphql(POSTS_QUERY, variables, referer=f"{BASE_URL}/{username}/")
        if conn is None:
            return MediaPage()
        edges = conn.get("edges") if isinstance(conn, Mapping) else None
        if not isinstance(edges, list):
            raise UnexpectedResponse(detail="graphql:posts: unreadable connection")
        items = [m for m in (_media_item(e.get("node") if isinstance(e, Mapping) else None) for e in edges) if m]
        info = conn.get("page_info")
        info = info if isinstance(info, Mapping) else {}
        end = info.get("end_cursor")
        next_cursor = f"{_GQL_CURSOR}{end}" if info.get("has_next_page") and end else None
        return MediaPage(items=items, next_cursor=next_cursor)

    def _medias_rest(self, user_id: str, max_id: str | None) -> MediaPage:
        params = {"count": str(MEDIA_PAGE_SIZE)}
        if max_id:
            params["max_id"] = max_id
        payload = self._get(FEED_PATH.format(user_id=user_id), "feed", params=params)
        raw = payload.get("items")
        if not isinstance(raw, list):
            raise UnexpectedResponse(detail="feed: no items list")
        items = [m for m in (_media_item(x) for x in raw) if m]
        nxt = payload.get("next_max_id")
        more = payload.get("more_available", True) is not False
        return MediaPage(items=items, next_cursor=f"{_REST_CURSOR}{nxt}" if nxt and more else None)

    def _username_for(self, user_id: str) -> str:
        if user_id not in self._usernames and user_id == self.session.user_pk and self.session.username:
            self._usernames[user_id] = self.session.username
        if user_id not in self._usernames:
            self.profile_by_pk(user_id)
        return self._usernames[user_id]

    def media_likers(self, media_id: str) -> list[UserSummary]:
        payload = self._get(LIKERS_PATH.format(media_id=_clean_media_id(media_id)), "likers")
        raw = payload.get("users")
        if not isinstance(raw, list):
            raise UnexpectedResponse(detail="likers: no users list")
        return [u for u in (_user_summary(x) for x in raw) if u is not None]

    def media_comments_page(self, media_id: str, cursor: str | None = None) -> CommentPage:
        params = dict(COMMENTS_PARAMS)
        if cursor:
            if cursor.startswith(_MAX_CURSOR):
                params["max_id"] = cursor[len(_MAX_CURSOR):]
            else:
                params["min_id"] = cursor[len(_MIN_CURSOR):] if cursor.startswith(_MIN_CURSOR) else cursor
        payload = self._get(COMMENTS_PATH.format(media_id=_clean_media_id(media_id)), "comments", params=params)
        comments = payload.get("comments")
        if not isinstance(comments, list):
            raise UnexpectedResponse(detail="comments: no comments list")
        authors: list[UserSummary] = []
        for comment in comments:
            if not isinstance(comment, Mapping):
                continue
            for item in (comment, *(comment.get("preview_child_comments") or [])):
                author = _user_summary(item.get("user")) if isinstance(item, Mapping) else None
                if author is not None:
                    authors.append(author)
        next_cursor = _next_comments_cursor(payload)
        return CommentPage(authors=authors, next_cursor=None if next_cursor == cursor else next_cursor)

    # ------------------------------------------------------------------ #
    # Session
    # ------------------------------------------------------------------ #
    def exported_cookies(self) -> list[dict]:
        """The cookie jar in Session.cookies (Playwright) format, values refreshed by Set-Cookie."""
        originals = {_cookie_key(c.get("name"), c.get("domain"), c.get("path")): c for c in self._cookies_in}
        result: list[dict] = []
        for ck in self._http.cookies.jar:
            if not _is_ig_domain(ck.domain):
                continue
            item = dict(originals.get(_cookie_key(ck.name, ck.domain, ck.path)) or {})
            item.update(name=ck.name, value=ck.value or "", path=ck.path or "/")
            item["domain"] = item.get("domain") or ck.domain
            if ck.expires is not None:
                item["expires"] = float(ck.expires)
            item.setdefault("expires", -1)
            item.setdefault("httpOnly", ck.has_nonstandard_attr("HttpOnly"))
            item.setdefault("secure", bool(ck.secure))
            item.setdefault("sameSite", ck.get_nonstandard_attr("SameSite") or "Lax")
            result.append(item)
        return result

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "IGClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ------------------------------------------------------------------ #
    # GraphQL
    # ------------------------------------------------------------------ #
    def _graphql(self, query: GraphQLQuery, variables: dict, *, referer: str | None = None) -> Any:
        """Run a persisted query and return ``data[query.root]`` (None = "no such object").

        Tries the known doc_ids in order and remembers the one that works. Raises
        _Unavailable when none works (remembered: later calls fail without a request).
        """
        endpoint = f"graphql:{query.key}"
        if query.key in self._dead:
            raise _Unavailable(endpoint, 0, "unavailable for this session")
        error: _Unavailable | None = None
        for index in range(self._doc_index.get(query.key, 0), len(query.doc_ids)):
            try:
                result = self._graphql_once(query, query.doc_ids[index], variables, referer)
            except _Unavailable as exc:
                error = exc
                if exc.endpoint_level:
                    break
                continue
            self._doc_index[query.key] = index
            return result
        self._dead.add(query.key)
        raise error or _Unavailable(endpoint, 0, "no known doc_id works")

    def _graphql_once(self, query: GraphQLQuery, doc_id: str, variables: dict, referer: str | None) -> Any:
        endpoint = f"graphql:{query.key}"
        for attempt in range(2):
            form = {"variables": json.dumps(variables, separators=(",", ":"), ensure_ascii=False),
                    "doc_id": doc_id, "server_timestamps": "true"}
            headers = {"Referer": referer or f"{BASE_URL}/"}
            if query.friendly_name:
                form.update(fb_api_caller_class="RelayModern", fb_api_req_friendly_name=query.friendly_name)
                headers["X-FB-Friendly-Name"] = query.friendly_name
            tokens = self._page_tokens()        # both GraphQL paths refuse requests without them
            form.update(_web_form(tokens, self._viewer_pk()))
            headers["X-FB-LSD"] = tokens["lsd"]
            payload = self._call("POST", query.path, endpoint, data=form, headers=headers)
            code = payload.get("error")
            if isinstance(code, int) and not isinstance(code, bool):     # {"error": 1357004, ...} envelope
                if code in FB_NOT_LOGGED_IN_CODES:
                    raise LoginRequired(detail=f"{endpoint}: error {code}")
                if code in FB_BAD_TOKEN_CODES and attempt == 0:
                    self._tokens = None         # stale page tokens: reload them once
                    continue
                raise _Unavailable(endpoint, 200, f"error {code}")
            return _graphql_data(payload, query, endpoint)
        raise _Unavailable(endpoint, 200, "page tokens refused")

    def _page_tokens(self) -> dict[str, str]:
        """fb_dtsg / lsd / av from the logged-in home page (one request per client)."""
        if self._tokens is None:
            resp = self._send("GET", HOME_PATH, "home", navigation=True)
            status = resp.status_code
            if 300 <= status < 400:
                raise self._redirect_error(resp, "home")
            if status == 429:
                raise RateLimited(retry_after=_retry_after(resp), status=status, detail="home HTTP 429")
            if status >= 500:
                raise NetworkError(status=status, detail=f"home HTTP {status}")
            html = resp.text if status == 200 else ""
            dtsg, lsd, av = FB_DTSG_RE.search(html), LSD_RE.search(html), AV_RE.search(html)
            if not dtsg or not lsd:
                raise _Unavailable("home", status, "no tokens in the page")
            self._tokens = {"fb_dtsg": dtsg.group(1), "lsd": lsd.group(1), "av": av.group(1) if av else ""}
        return self._tokens

    # ------------------------------------------------------------------ #
    # HTTP
    # ------------------------------------------------------------------ #
    def _get(self, path: str, endpoint: str, *, params: dict | None = None) -> dict:
        """GET a JSON endpoint without fallback (_Unavailable becomes UnexpectedResponse)."""
        try:
            return self._call("GET", path, endpoint, params=params)
        except _Unavailable as exc:
            raise exc.to_error() from None

    def _call(self, method: str, path: str, endpoint: str, *, params: dict | None = None,
              data: dict | None = None, headers: dict | None = None) -> dict:
        resp = self._send(method, path, endpoint, params=params, data=data, headers=headers)
        return self._payload(resp, endpoint)

    def _send(self, method: str, path: str, endpoint: str, *, params: dict | None = None,
              data: dict | None = None, headers: dict | None = None, navigation: bool = False) -> httpx.Response:
        self.pacer.wait()
        request_headers = self._navigation_headers() if navigation else self._api_headers(method)
        if headers:
            request_headers.update(headers)
        try:
            resp = self._http.request(method, path, params=params, data=data, headers=request_headers)
        except httpx.TimeoutException:
            raise NetworkError(detail=f"{endpoint}: timeout") from None
        except httpx.RequestError as exc:
            raise NetworkError(detail=f"{endpoint}: {type(exc).__name__}") from None
        log.debug("Instagram %s %s -> HTTP %s", method, endpoint, resp.status_code)
        claim = resp.headers.get("x-ig-set-www-claim", "").strip()
        if claim:
            self._www_claim = claim
        if self._had_session_cookie and not self._cookie("sessionid"):
            raise LoginRequired(status=resp.status_code, detail=f"{endpoint}: Instagram deleted the session cookie")
        return resp

    def _api_headers(self, method: str) -> dict[str, str]:
        headers = {
            "Accept": "*/*",
            "Referer": f"{BASE_URL}/",
            "X-ASBD-ID": ASBD_ID,
            "X-IG-App-ID": IG_APP_ID,
            "X-IG-WWW-Claim": self._www_claim,
            "X-Requested-With": "XMLHttpRequest",
            "X-Web-Session-ID": self._web_session_id,
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Site": "same-origin",
        }
        csrftoken = self._cookie("csrftoken")      # read per request: follows Set-Cookie refreshes
        if csrftoken:
            headers["X-CSRFToken"] = csrftoken
        if method == "POST":
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            headers["Origin"] = BASE_URL
        return headers

    @staticmethod
    def _navigation_headers() -> dict[str, str]:
        return {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
            "Sec-Fetch-User": "?1",
            "Upgrade-Insecure-Requests": "1",
        }

    def _payload(self, resp: httpx.Response, endpoint: str) -> dict:
        """The JSON object of a successful answer, or the matching error (docs/INSTAGRAM_API.md §7)."""
        status = resp.status_code
        if 300 <= status < 400:
            raise self._redirect_error(resp, endpoint)
        payload = _decode_json(resp)
        if status == 429:
            raise RateLimited(retry_after=_retry_after(resp), status=status, detail=f"{endpoint} HTTP 429")
        if isinstance(payload, Mapping):
            error = _payload_error(payload, status, endpoint)
            if error is not None:
                if isinstance(error, RateLimited):
                    error.retry_after = _retry_after(resp)
                raise error
        if status >= 400:
            raise _status_error(status, endpoint)
        family = _family(endpoint)
        if payload is None:
            # Instagram throttles by answering its HTML page in the middle of a list; on an
            # endpoint that never answered JSON here, HTML rather means it changed or is gone.
            if family in self._working:
                raise RateLimited(status=status, detail=f"{endpoint}: HTML page instead of JSON")
            raise _Unavailable(endpoint, status, "HTML page instead of JSON")
        if not isinstance(payload, Mapping):
            raise UnexpectedResponse(status=status, detail=f"{endpoint}: unexpected JSON")
        self._working.add(family)
        return dict(payload)

    def _redirect_error(self, resp: httpx.Response, endpoint: str) -> Exception:
        location = resp.headers.get("location", "")
        target = urljoin(f"{BASE_URL}/", location) if location else ""
        path = urlsplit(target).path.lower()
        if path.startswith(CHECKPOINT_REDIRECTS):
            return CheckpointRequired(checkpoint_url=target, status=resp.status_code,
                                      detail=f"{endpoint}: redirected to a security check")
        if path.startswith(LOGIN_REDIRECTS):
            return LoginRequired(status=resp.status_code, detail=f"{endpoint}: redirected to the login page")
        return _Unavailable(endpoint, resp.status_code, "unexpected redirect")

    def _cookie(self, name: str) -> str | None:
        for ck in self._http.cookies.jar:
            if ck.name == name and ck.value and _is_ig_domain(ck.domain):
                return ck.value
        return None


# --------------------------------------------------------------------------- #
# Error mapping
# --------------------------------------------------------------------------- #
def _payload_error(payload: Mapping, status: int, endpoint: str) -> IGError | None:
    """Error carried by a JSON answer ({"message": ..., "status": "fail"}), or None."""
    message = str(payload.get("message") or "")
    low = message.casefold()
    error_type = str(payload.get("error_type") or "").casefold()
    detail = f"{endpoint} HTTP {status}" + (f": {message[:80]}" if message else "")
    if (low in CHECKPOINT_MESSAGES or "checkpoint" in error_type or "challenge" in error_type
            or payload.get("checkpoint_url") or isinstance(payload.get("challenge"), Mapping)):
        return CheckpointRequired(checkpoint_url=_checkpoint_url(payload), status=status, detail=detail)
    if status < 400 and payload.get("status") != "fail":
        return None
    if low in LOGIN_MESSAGES or error_type in LOGIN_MESSAGES:
        return LoginRequired(status=status, detail=detail)
    # "Please wait a few minutes" comes with require_login=true but is a temporary block.
    if any(t in low for t in RATE_LIMIT_MESSAGES) or payload.get("spam") is True or "rate_limit" in error_type:
        return RateLimited(status=status, detail=detail)
    if any(t in low for t in PRIVATE_MESSAGES):
        return PrivateProfile(status=status, detail=detail)
    if any(t in low for t in NOT_FOUND_MESSAGES):
        return NotFound(status=status, detail=detail)
    if payload.get("require_login") or status == 401:
        return LoginRequired(status=status, detail=detail)
    if status == 404:
        return NotFound(status=status, detail=detail)
    if status >= 500:
        return NetworkError(status=status, detail=detail)
    return UnexpectedResponse(status=status, detail=detail)


def _status_error(status: int, endpoint: str) -> Exception:
    """Error for a non-2xx answer whose body is not a JSON object."""
    if status == 401:
        return LoginRequired(status=status, detail=f"{endpoint} HTTP 401")
    if status >= 500:
        return NetworkError(status=status, detail=f"{endpoint} HTTP {status}")
    if status in (400, 404, 405, 410):     # Instagram's HTML app shell: the route is gone
        return _Unavailable(endpoint, status, "HTML page")
    return UnexpectedResponse(status=status, detail=f"{endpoint} HTTP {status}")


def _family(endpoint: str) -> str:
    """Endpoints that share a backend: both lists count as one for the throttling heuristic."""
    return "friendships" if endpoint in ("followers", "following") else endpoint


def _graphql_data(payload: Mapping, query: GraphQLQuery, endpoint: str) -> Any:
    data = payload.get("data")
    value = data.get(query.root) if isinstance(data, Mapping) else None
    if value is None:
        error = _graphql_error(payload, endpoint)
        if error is not None:
            raise error
        if not isinstance(data, Mapping) or query.root not in data:
            raise _Unavailable(endpoint, 200, "GraphQL query refused", endpoint_level=False)
    return value


def _graphql_error(payload: Mapping, endpoint: str) -> IGError | None:
    errors = payload.get("errors")
    for item in errors if isinstance(errors, list) else []:
        if not isinstance(item, Mapping):
            continue
        text = " ".join(str(item.get(k) or "") for k in ("message", "summary", "description")).casefold()
        detail = f"{endpoint}: {text[:80]}"
        if item.get("code") in GRAPHQL_RATE_LIMIT_CODES or any(t in text for t in RATE_LIMIT_MESSAGES):
            return RateLimited(detail=detail)
        if item.get("requires_reauth") or any(t in text for t in LOGIN_MESSAGES):
            return LoginRequired(detail=detail)
        if any(t in text for t in PRIVATE_MESSAGES):
            return PrivateProfile(detail=detail)
        if any(t in text for t in NOT_FOUND_MESSAGES):
            return NotFound(detail=detail)
    return None


def _checkpoint_url(payload: Mapping) -> str | None:
    url = payload.get("checkpoint_url")
    challenge = payload.get("challenge")
    if not url and isinstance(challenge, Mapping):
        url = challenge.get("url") or challenge.get("api_path")
    return urljoin(f"{BASE_URL}/", url) if isinstance(url, str) and url else None


def _retry_after(resp: httpx.Response) -> float | None:
    value = (resp.headers.get("retry-after") or "").strip()
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        return max(0.0, (parsedate_to_datetime(value) - util.utcnow()).total_seconds())
    except (TypeError, ValueError, IndexError):
        return None


def _single_profile_id(text: str, endpoint: str) -> str | None:
    """The profile id carried by a route definition / profile page; None when there is none."""
    ids = set(PAGE_ID_RE.findall(text)) or set(PROFILE_ID_RE.findall(text))
    if len(ids) > 1:
        raise _Unavailable(endpoint, 200, "several profile ids in the answer")
    return ids.pop() if ids else None


def _decode_json(resp: httpx.Response) -> Any:
    """Parsed JSON body, or None for HTML / empty / invalid bodies (whatever the content-type says)."""
    body = resp.text.lstrip()
    if body.startswith(JS_GUARD):
        body = body[len(JS_GUARD):].lstrip()
    if not body or body[0] not in "{[":
        return None
    try:
        return json.loads(body)
    except ValueError:
        return None


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #
def _id_str(value: Any) -> str | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return str(value) if value > 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        return value.strip()
    return None


def _user_pk(d: Mapping) -> str | None:
    # Newer responses may carry a Facebook id in "id": the Instagram id is pk / pk_id first.
    for key in ("pk", "pk_id", "strong_id__", "id"):
        pk = _id_str(d.get(key))
        if pk:
            return pk
    return None


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _flag(value: Any) -> bool | None:
    return None if value is None else bool(value)


def _user_summary(d: Any) -> UserSummary | None:
    if not isinstance(d, Mapping):
        return None
    pk, username = _user_pk(d), d.get("username")
    if not pk or not isinstance(username, str) or not username:
        return None
    return UserSummary(pk=pk, username=username, full_name=_text(d.get("full_name")),
                       is_private=bool(d.get("is_private")), is_verified=bool(d.get("is_verified")),
                       profile_pic_url=_text(d.get("profile_pic_url")))


def _count(d: Mapping, flat: str, edge: str) -> int | None:
    value = d.get(flat)
    if value is None and isinstance(d.get(edge), Mapping):
        value = d[edge].get("count")
    return _int(value)


def _parse_profile(d: Any, expected_pk: str | None) -> Profile | None:
    """Profile from the GraphQL (Polaris), v1 or legacy web_profile_info user shapes."""
    if not isinstance(d, Mapping):
        return None
    pk = _id_str(d.get("pk")) or _id_str(d.get("pk_id")) or expected_pk or _user_pk(d)
    username = d.get("username")
    if not pk or not isinstance(username, str) or not username:
        return None
    fs = d.get("friendship_status") if isinstance(d.get("friendship_status"), Mapping) else {}

    def relation(flat: str, key: str) -> bool | None:
        return _flag(d[flat]) if d.get(flat) is not None else _flag(fs.get(key))

    hd = d.get("hd_profile_pic_url_info")
    picture = (_text(d.get("profile_pic_url")) or _text(d.get("profile_pic_url_hd"))
               or (_text(hd.get("url")) if isinstance(hd, Mapping) else ""))
    return Profile(
        pk=pk, username=username, full_name=_text(d.get("full_name")),
        is_private=bool(d.get("is_private")), is_verified=bool(d.get("is_verified")),
        profile_pic_url=picture, biography=_text(d.get("biography")),
        followers_count=_count(d, "follower_count", "edge_followed_by"),
        following_count=_count(d, "following_count", "edge_follow"),
        media_count=_count(d, "media_count", "edge_owner_to_timeline_media"),
        followed_by_viewer=relation("followed_by_viewer", "following"),
        follows_viewer=relation("follows_viewer", "followed_by"),
        requested_by_viewer=relation("requested_by_viewer", "outgoing_request"),
    )


def _exact_match(items: list, name: str, *, nested: bool) -> str | None:
    for item in items:
        user = item.get("user") if nested and isinstance(item, Mapping) else item
        if isinstance(user, Mapping) and str(user.get("username") or "").lower() == name:
            pk = _user_pk(user)
            if pk:
                return pk
    return None


def _media_item(d: Any) -> MediaItem | None:
    if not isinstance(d, Mapping):
        return None
    pk = _id_str(d.get("pk")) or _id_str(str(d.get("id") or "").split("_", 1)[0])
    if not pk:
        return None
    taken = d.get("taken_at")
    taken_at = util.ts_to_iso(taken) if isinstance(taken, (int, float)) and not isinstance(taken, bool) and taken > 0 \
        else ""
    caption = d.get("caption")
    text = caption.get("text") if isinstance(caption, Mapping) else caption
    likes = _int(d.get("like_count"))
    if d.get("like_and_view_counts_disabled") and not likes:
        likes = None                                    # hidden by the owner
    return MediaItem(id=pk, code=_text(d.get("code") or d.get("shortcode")), taken_at=taken_at,
                     media_type=_int(d.get("media_type")) or 1, like_count=likes,
                     comment_count=_int(d.get("comment_count")), thumbnail_url=_thumbnail(d),
                     caption=_text(text))


def _thumbnail(d: Mapping) -> str:
    carousel = d.get("carousel_media")
    for source in [d, *(carousel[:1] if isinstance(carousel, list) else [])]:
        versions = source.get("image_versions2") if isinstance(source, Mapping) else None
        candidates = versions.get("candidates") if isinstance(versions, Mapping) else None
        urls = [c for c in candidates or [] if isinstance(c, Mapping) and _text(c.get("url"))]
        if urls:
            small = [c for c in urls if (_int(c.get("width")) or 0) >= 320]
            best = min(small, key=lambda c: _int(c.get("width")) or 0) if small else urls[0]
            return best["url"]
    return _text(d.get("display_uri") or d.get("thumbnail_url") or d.get("display_url"))


def _next_list_cursor(payload: Mapping) -> str | None:
    nxt = payload.get("next_max_id")
    if nxt is None or nxt == "" or payload.get("has_more") is False:
        return None
    return str(nxt)


def _next_comments_cursor(payload: Mapping) -> str | None:
    if payload.get("next_min_id") and payload.get("has_more_headload_comments") is not False:
        return f"{_MIN_CURSOR}{payload['next_min_id']}"
    if payload.get("next_max_id") and payload.get("has_more_comments") is not False:
        return f"{_MAX_CURSOR}{payload['next_max_id']}"
    return None


def _web_form(tokens: Mapping[str, str], viewer_pk: str | None = None) -> dict[str, str]:
    """Fields the web client adds to its GraphQL queries (av = the logged-in account)."""
    fb_dtsg = tokens["fb_dtsg"]
    form = {"__d": "www", "__user": "0", "__a": "1", "__comet_req": "7", "fb_dtsg": fb_dtsg,
            "jazoest": "2" + str(sum(ord(c) for c in fb_dtsg)), "lsd": tokens["lsd"]}
    av = tokens.get("av") or viewer_pk
    if av:
        form["av"] = av
    return form


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def _clean_id(value: Any) -> str:
    text = str(value).strip()
    if not text.isdigit():
        raise NotFound(detail="invalid Instagram id")
    return text


def _clean_media_id(value: Any) -> str:
    text = str(value).strip()
    if not MEDIA_ID_RE.fullmatch(text):
        raise NotFound(detail="invalid media id")
    return text


def _is_ig_domain(domain: Any) -> bool:
    host = str(domain or "").lower().lstrip(".")
    return host == "instagram.com" or host.endswith(".instagram.com")


def _norm_domain(domain: Any) -> str:
    value = str(domain or COOKIE_DOMAIN).strip().lower()
    return COOKIE_DOMAIN if value == "instagram.com" else value


def _cookie_key(name: Any, domain: Any, path: Any) -> tuple[str, str, str]:
    return str(name), _norm_domain(domain), str(path or "/")


def _jar_from(cookies: list[dict]) -> httpx.Cookies:
    jar = httpx.Cookies()
    for c in cookies:
        if c.get("name") and c.get("value") is not None:
            jar.set(str(c["name"]), str(c["value"]), domain=_norm_domain(c.get("domain")),
                    path=str(c.get("path") or "/"))
    return jar


def _new_web_session_id() -> str:
    """X-Web-Session-ID: three groups of six base-36 characters, one value per client."""
    alphabet = string.digits + string.ascii_lowercase
    rng = random.SystemRandom()
    return ":".join("".join(rng.choice(alphabet) for _ in range(6)) for _ in range(3))
