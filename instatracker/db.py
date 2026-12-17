"""SQLite storage: schema, connections and settings.

Rules for every module:
- open short-lived connections with ``with db.connection() as conn:`` (commits
  on success, rolls back on error, always closes);
- NEVER keep a transaction open while waiting on the network (Instagram
  requests, sleeps): read what you need, close, do the I/O, then reopen to write;
- timestamps are ISO-8601 UTC strings produced by ``util.now_iso()``.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from . import config, util

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL                                   -- JSON-encoded
);

-- Every Instagram account we have ever seen (followers, followings, targets, likers...).
CREATE TABLE IF NOT EXISTS accounts (
    pk                TEXT PRIMARY KEY,                   -- Instagram numeric user id, as text
    username          TEXT NOT NULL,                      -- latest known username
    full_name         TEXT NOT NULL DEFAULT '',
    is_private        INTEGER NOT NULL DEFAULT 0,
    is_verified       INTEGER NOT NULL DEFAULT 0,
    profile_pic_url   TEXT NOT NULL DEFAULT '',           -- signed CDN URL (expires); served via /api/avatar/{pk}
    first_seen_at     TEXT NOT NULL,
    last_seen_at      TEXT NOT NULL,
    status            TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'not_found')),
    status_checked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_accounts_username ON accounts(username);

CREATE TABLE IF NOT EXISTS username_history (
    pk            TEXT NOT NULL REFERENCES accounts(pk) ON DELETE CASCADE,
    username      TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at  TEXT NOT NULL,
    PRIMARY KEY (pk, username)
);
CREATE INDEX IF NOT EXISTS idx_username_history_username ON username_history(username);

-- Profiles whose lists we scan: my account (is_me = 1, at most one) + watched profiles.
CREATE TABLE IF NOT EXISTS targets (
    pk                  TEXT PRIMARY KEY REFERENCES accounts(pk),
    is_me               INTEGER NOT NULL DEFAULT 0,
    added_at            TEXT NOT NULL,
    auto_scan           INTEGER NOT NULL DEFAULT 0,       -- included in scheduled scans (me: always)
    followers_count     INTEGER,                          -- counters from the last profile fetch
    following_count     INTEGER,
    media_count         INTEGER,
    biography           TEXT NOT NULL DEFAULT '',
    followed_by_viewer  INTEGER,                          -- I follow this profile (NULL = unknown)
    follows_viewer      INTEGER,                          -- this profile follows me
    is_accessible       INTEGER NOT NULL DEFAULT 1,       -- 0 = private and I don't follow it
    profile_fetched_at  TEXT,
    last_seen_event_id  INTEGER NOT NULL DEFAULT 0        -- events with a higher id are shown as "new"
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_targets_single_me ON targets(is_me) WHERE is_me = 1;

CREATE TABLE IF NOT EXISTS scans (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    target_pk           TEXT NOT NULL REFERENCES targets(pk) ON DELETE CASCADE,
    job_id              INTEGER,
    trigger             TEXT NOT NULL DEFAULT 'manual' CHECK (trigger IN ('manual', 'scheduled', 'demo')),
    status              TEXT NOT NULL DEFAULT 'running'
                        CHECK (status IN ('running', 'complete', 'incomplete', 'failed', 'cancelled')),
    started_at          TEXT NOT NULL,
    finished_at         TEXT,
    followers_expected  INTEGER,                          -- counters shown on the profile at scan time
    following_expected  INTEGER,
    followers_fetched   INTEGER NOT NULL DEFAULT 0,
    following_fetched   INTEGER NOT NULL DEFAULT 0,
    followers_complete  INTEGER NOT NULL DEFAULT 0,       -- pagination ended normally AND count within tolerance
    following_complete  INTEGER NOT NULL DEFAULT 0,
    forced              INTEGER NOT NULL DEFAULT 0,       -- user accepted an incomplete scan as a baseline
    suspicious          INTEGER NOT NULL DEFAULT 0,       -- abnormal diff waiting for user confirmation
    prev_scan_id        INTEGER REFERENCES scans(id) ON DELETE SET NULL,   -- baseline it was compared to
    summary_json        TEXT,                             -- see docs/SPEC.md "Scan summary"
    error_kind          TEXT,
    error               TEXT                              -- French, user-facing
);
CREATE INDEX IF NOT EXISTS idx_scans_target ON scans(target_pk, id);

-- Full snapshot of both lists for every scan.
CREATE TABLE IF NOT EXISTS scan_edges (
    scan_id     INTEGER NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
    list        TEXT NOT NULL CHECK (list IN ('followers', 'following')),
    account_pk  TEXT NOT NULL REFERENCES accounts(pk),
    username    TEXT NOT NULL,                            -- username at scan time
    position    INTEGER NOT NULL,                         -- 0 = first item returned by Instagram
    PRIMARY KEY (scan_id, list, account_pk)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_scan_edges_account ON scan_edges(account_pk);

-- Changes between two consecutive baselines of the same target.
CREATE TABLE IF NOT EXISTS events (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    target_pk     TEXT NOT NULL REFERENCES targets(pk) ON DELETE CASCADE,
    scan_id       INTEGER NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
    prev_scan_id  INTEGER REFERENCES scans(id) ON DELETE SET NULL,
    type          TEXT NOT NULL CHECK (type IN ('follower_gained', 'follower_lost', 'following_added',
                                                'following_removed', 'username_changed')),
    account_pk    TEXT NOT NULL REFERENCES accounts(pk),
    username      TEXT NOT NULL,                          -- username when detected (the NEW one for username_changed)
    old_username  TEXT,                                   -- username_changed only
    reason        TEXT CHECK (reason IS NULL OR reason IN ('unfollowed', 'not_found', 'unchecked')),
    detected_at   TEXT NOT NULL                           -- finished_at of scan_id
);
CREATE INDEX IF NOT EXISTS idx_events_target ON events(target_pk, id);
CREATE INDEX IF NOT EXISTS idx_events_account ON events(account_pk);
CREATE INDEX IF NOT EXISTS idx_events_scan ON events(scan_id);

-- User annotations, global (not per target).
CREATE TABLE IF NOT EXISTS account_flags (
    pk              TEXT PRIMARY KEY REFERENCES accounts(pk),
    whitelisted     INTEGER NOT NULL DEFAULT 0,
    whitelisted_at  TEXT,
    handled         INTEGER NOT NULL DEFAULT 0,
    handled_at      TEXT,
    note            TEXT NOT NULL DEFAULT '',
    updated_at      TEXT NOT NULL
);

-- Official Instagram data export ("Télécharger vos informations").
CREATE TABLE IF NOT EXISTS export_imports (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    imported_at     TEXT NOT NULL,
    filename        TEXT NOT NULL,
    owner_username  TEXT,                                 -- account owner found in the export, if any
    counts_json     TEXT NOT NULL                         -- {"follower": 812, "following": 640, ...}
);

CREATE TABLE IF NOT EXISTS export_relations (
    import_id   INTEGER NOT NULL REFERENCES export_imports(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL,                            -- follower | following | pending_sent | recent_request |
                                                          -- recently_unfollowed | close_friend | blocked | restricted | hide_story_from
    username    TEXT NOT NULL,                            -- lowercase
    timestamp   INTEGER,                                  -- unix seconds (UTC), NULL if absent
    PRIMARY KEY (import_id, kind, username)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_export_relations_username ON export_relations(username);

-- Ghost followers / top fans analysis.
CREATE TABLE IF NOT EXISTS engagement_runs (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    target_pk        TEXT NOT NULL REFERENCES targets(pk) ON DELETE CASCADE,
    job_id           INTEGER,
    status           TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'complete', 'failed', 'cancelled')),
    started_at       TEXT NOT NULL,
    finished_at      TEXT,
    posts_requested  INTEGER NOT NULL,
    posts_analyzed   INTEGER NOT NULL DEFAULT 0,
    base_scan_id     INTEGER REFERENCES scans(id) ON DELETE SET NULL,   -- follower snapshot used
    error_kind       TEXT,
    error            TEXT
);

CREATE TABLE IF NOT EXISTS engagement_posts (
    run_id              INTEGER NOT NULL REFERENCES engagement_runs(id) ON DELETE CASCADE,
    media_id            TEXT NOT NULL,
    code                TEXT NOT NULL DEFAULT '',
    taken_at            TEXT,
    media_type          INTEGER,
    thumbnail_url       TEXT NOT NULL DEFAULT '',
    caption             TEXT NOT NULL DEFAULT '',
    like_count          INTEGER,
    comment_count       INTEGER,
    likers_fetched      INTEGER NOT NULL DEFAULT 0,
    commenters_fetched  INTEGER NOT NULL DEFAULT 0,
    position            INTEGER NOT NULL,                 -- 0 = most recent post
    PRIMARY KEY (run_id, media_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS engagement_interactions (
    run_id      INTEGER NOT NULL REFERENCES engagement_runs(id) ON DELETE CASCADE,
    media_id    TEXT NOT NULL,
    account_pk  TEXT NOT NULL REFERENCES accounts(pk),
    kind        TEXT NOT NULL CHECK (kind IN ('like', 'comment')),
    count       INTEGER NOT NULL DEFAULT 1,               -- number of comments for kind = 'comment'
    PRIMARY KEY (run_id, media_id, account_pk, kind)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_engagement_interactions_account ON engagement_interactions(account_pk);

-- Background work (scans, engagement analyses), shared between the server and
-- the scheduled-task process.
CREATE TABLE IF NOT EXISTS jobs (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    kind              TEXT NOT NULL CHECK (kind IN ('scan', 'engagement')),
    target_pk         TEXT REFERENCES targets(pk) ON DELETE CASCADE,
    trigger           TEXT NOT NULL DEFAULT 'manual' CHECK (trigger IN ('manual', 'scheduled', 'demo')),
    status            TEXT NOT NULL DEFAULT 'queued'
                      CHECK (status IN ('queued', 'running', 'done', 'failed', 'cancelled')),
    params_json       TEXT NOT NULL DEFAULT '{}',
    progress_json     TEXT NOT NULL DEFAULT '{}',
    result_json       TEXT,
    error_kind        TEXT,
    error             TEXT,
    cancel_requested  INTEGER NOT NULL DEFAULT 0,
    pid               INTEGER,
    created_at        TEXT NOT NULL,
    started_at        TEXT,
    finished_at       TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, id);
"""


# --------------------------------------------------------------------------- #
# Connections
# --------------------------------------------------------------------------- #
def connect(path: Path | str | None = None) -> sqlite3.Connection:
    """Open a new connection (caller closes it). Prefer :func:`connection`."""
    conn = sqlite3.connect(str(path or config.db_path()), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.create_function("fold", 1, util.fold, deterministic=True)
    return conn


@contextmanager
def connection(path: Path | str | None = None) -> Iterator[sqlite3.Connection]:
    """``with db.connection() as conn:`` — commit on success, rollback on error, always close."""
    conn = connect(path)
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(path: Path | str | None = None) -> None:
    """Create the data directory and the schema (idempotent)."""
    config.ensure_dirs()
    conn = connect(path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        if row is None:
            conn.execute("INSERT INTO meta (key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
        else:
            _migrate(conn, int(row["value"]))
        conn.commit()
    finally:
        conn.close()


def _migrate(conn: sqlite3.Connection, current: int) -> None:
    """Apply migrations from `current` to SCHEMA_VERSION (none yet)."""
    if current > SCHEMA_VERSION:
        raise RuntimeError(
            f"La base de données vient d'une version plus récente d'InstaTracker (schéma {current})."
        )
    # Future migrations go here: if current < 2: ...; then update meta.


def row_to_dict(row: sqlite3.Row | None) -> dict | None:
    return dict(row) if row is not None else None


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #
def get_setting(conn: sqlite3.Connection, key: str) -> Any:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if row is None:
        return config.DEFAULT_SETTINGS.get(key)
    return util.json_loads(row["value"], config.DEFAULT_SETTINGS.get(key))


def get_settings(conn: sqlite3.Connection) -> dict:
    values = dict(config.DEFAULT_SETTINGS)
    for row in conn.execute("SELECT key, value FROM settings"):
        if row["key"] in values:
            values[row["key"]] = util.json_loads(row["value"], values[row["key"]])
    return values


def set_setting(conn: sqlite3.Connection, key: str, value: Any) -> None:
    if key not in config.DEFAULT_SETTINGS:
        raise KeyError(key)
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, util.json_dumps(value)),
    )


def update_settings(conn: sqlite3.Connection, values: dict) -> dict:
    for key, value in values.items():
        set_setting(conn, key, value)
    return get_settings(conn)
