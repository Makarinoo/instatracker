"""Demo mode (docs/SPEC.md §9.1): a simulated Instagram account with a realistic history.

:func:`seed` rebuilds the demo data directory with the REAL pipeline: a
``FakeInstagram`` world, real jobs (``jobs.create_job`` + ``jobs.run_job``),
the real scanner, engagement analysis and export import — only the clock is
simulated (``util.set_clock``) so that about 45 days of history are produced
in a few seconds.

At runtime the same world keeps living in memory (:func:`world`): the job
worker uses :func:`client_factory` (a day of simulated changes before every
manual scan, small delays so progress bars visibly move) and the login window
is replaced by :func:`demo_login`. Nothing here ever touches the network: the
fake world is served through ``httpx.MockTransport``.
"""
from __future__ import annotations

import logging
import math
import random
import shutil
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

import httpx

from . import accounts, config, db, diff, export_import, jobs, session_store, util
from .fake_instagram import FakeInstagram
from .ig_client import IGClient
from .locks import WorkerLock
from .models import Profile
from .pacing import Pacer
from .session_store import Session

log = logging.getLogger(__name__)

DEFAULT_SEED = 7
DEFAULT_DAYS = 45
# Watched profiles created by the seed; "secret.garden" (private, not followed) is
# left for the user to try adding.
WATCHED = ("lea.voyages", "studio.pixel", "marc.prive")
ME_EVERY_DAYS = 3                 # my account is scanned every 3 days...
WATCHED_EVERY_DAYS = 7            # ...watched profiles weekly
ENGAGEMENT_POSTS = 12
LAST_SCAN_HOURS_AGO = 3           # the latest simulated scans happened "a few hours ago"
RATE_LIMIT_AFTER_REQUESTS = 6     # injected rate limit during my 2nd scan (backoff path)
TRUNCATE_AFTER_PAGES = 3          # lea.voyages' latest scan: the followers list stops after 3 pages
SUSPICIOUS_MARGIN = 15            # extra followers removed beyond the suspicious threshold
RUNTIME_DELAY = 0.08              # seconds per request at runtime (tests set 0)
LOCK_TIMEOUT = 15.0

_world: FakeInstagram | None = None
_world_guard = threading.Lock()


class DemoError(RuntimeError):
    """The demo data could not be (re)built; the message is French and shown in the console."""


# --------------------------------------------------------------------------- #
# Runtime
# --------------------------------------------------------------------------- #
def world() -> FakeInstagram:
    """The simulated Instagram of this process (built by :func:`seed`, else from the default seed)."""
    global _world
    with _world_guard:
        if _world is None:
            _world = FakeInstagram.demo_world(DEFAULT_SEED)
        return _world


def set_world(value: FakeInstagram | None) -> None:
    """Replace the runtime world (seeding, tests). None: rebuilt lazily from the default seed."""
    global _world
    with _world_guard:
        _world = value


def client_factory(ctx, session: Session) -> IGClient:
    """jobs.JobManager client factory in demo mode: every manual scan first simulates one day."""
    w = world()
    if ctx.kind == "scan" and ctx.trigger == "manual":
        w.advance_day()
    return IGClient(w.session(), pacer=Pacer.fixed(RUNTIME_DELAY, is_cancelled=ctx.is_cancelled),
                    transport=w.transport())


def one_off_client(session: Session | None = None) -> IGClient:
    """Client for the API's single lookups (add a profile, check the session): instant, fake transport."""
    return world().client()


def demo_login() -> Session:
    """LoginManager(demo_login=...): the simulated account logs in without any window."""
    return world().session()


def validate(session: Session) -> Profile:
    """LoginManager(validate=...): never let demo cookies reach the real Instagram."""
    client = world().client()
    try:
        return client.current_user()
    finally:
        client.close()


# --------------------------------------------------------------------------- #
# Seeding
# --------------------------------------------------------------------------- #
class SimulatedClock:
    """util clock while seeding: a settable instant that moves forward a little at every reading,
    so that scans get distinct, increasing timestamps (and a plausible duration)."""

    STEP = timedelta(milliseconds=250)

    def __init__(self, start: datetime):
        self._now = start
        self._guard = threading.Lock()

    def __call__(self) -> datetime:
        with self._guard:
            self._now += self.STEP
            return self._now

    def set(self, value: datetime) -> None:
        """Jump to `value` (never backwards)."""
        with self._guard:
            self._now = max(self._now, value)

    def advance(self, **delta: float) -> None:
        with self._guard:
            self._now += timedelta(**delta)


class _TimedTransport(httpx.BaseTransport):
    """While seeding, every request to the fake Instagram takes simulated time, like a scan
    paced at the "normal" speed: stored scans get realistic durations."""

    def __init__(self, inner: httpx.BaseTransport, clock: SimulatedClock, rng: random.Random):
        self._inner = inner
        self._clock = clock
        self._rng = rng
        preset = config.SPEED_PRESETS["normal"]
        self._delays = (float(preset["min_delay"]), float(preset["max_delay"]))

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self._clock.advance(seconds=self._rng.uniform(*self._delays))
        return self._inner.handle_request(request)


def seed(fresh: bool = True, *, days: int = DEFAULT_DAYS, seed: int = DEFAULT_SEED) -> dict:
    """(Re)build the demo data directory with `days` days of simulated history. Returns stats.

    Only runs on a demo data directory (``config.set_data_dir(..., demo=True)``).
    fresh=True deletes the previous demo database and session first; fresh=False
    seeds into the existing database. The seeded world becomes the runtime :func:`world`.
    """
    if not config.is_demo():
        raise DemoError("demo.seed() ne s'exécute que sur le dossier de la démo.")
    started = time.monotonic()
    config.ensure_dirs()
    lock = WorkerLock()
    if not lock.acquire(blocking=True, timeout=LOCK_TIMEOUT):
        raise DemoError("La démo est déjà ouverte dans une autre fenêtre : ferme-la, puis relance demo.bat.")
    try:
        if fresh:
            _wipe_demo_files()
        db.init_db()
        end = util.utcnow()
        days = max(1, int(days))
        clock = SimulatedClock(end - timedelta(days=days, hours=LAST_SCAN_HOURS_AGO + 4))
        util.set_clock(clock)
        try:
            with _shared_connection():
                seeder = _Seeder(seed, days, end, clock)
                seeder.run()
        finally:
            util.reset_clock()
        set_world(seeder.world)
        stats = _stats(days)
    finally:
        lock.release()
    stats["seconds"] = round(time.monotonic() - started, 1)
    log.info("Demo seeded: %s", stats)
    return stats


class _SharedConnection:
    """Proxy around one real connection whose close() does nothing (see :func:`_shared_connection`)."""

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def close(self) -> None:
        pass

    def __enter__(self) -> "_SharedConnection":
        self._conn.__enter__()
        return self

    def __exit__(self, *exc) -> Any:
        return self._conn.__exit__(*exc)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)


@contextmanager
def _shared_connection() -> Iterator[None]:
    """While seeding, every ``db.connect()`` of THIS thread shares one connection.

    The real pipeline opens, commits (fsync) and closes a connection for each small
    write — hundreds per simulated month, about 5 ms each on Windows. Sharing one
    connection (synchronous=NORMAL, safe with WAL) makes seeding 2-3x faster with
    identical results. Other threads and other database paths are unaffected, and
    ``db.connect`` is restored even if seeding fails.
    """
    original = db.connect
    owner = threading.get_ident()
    target = config.db_path()
    real = original(target)
    real.execute("PRAGMA synchronous = NORMAL")
    proxy = _SharedConnection(real)

    def connect(path: Path | str | None = None) -> Any:
        if threading.get_ident() != owner or (path is not None and Path(path) != target):
            return original(path)
        return proxy

    db.connect = connect
    try:
        yield
        real.commit()
    finally:
        db.connect = original
        real.close()                # after a failure, uncommitted changes are rolled back


def _wipe_demo_files() -> None:
    """Delete the previous demo database, session and caches (never the lock file or the logs)."""
    base = config.data_dir()
    names = [config.db_path().name + suffix for suffix in ("", "-wal", "-shm", "-journal")]
    names += [config.session_path().name, config.session_path().with_suffix(".tmp").name,
              config.login_result_path().name]
    try:
        for name in names:
            (base / name).unlink(missing_ok=True)
        for folder in (config.avatars_dir(), config.browser_profile_dir()):
            if folder.exists():
                shutil.rmtree(folder)
    except OSError as exc:
        raise DemoError("Impossible de réinitialiser la démo : elle est peut-être déjà ouverte dans une "
                        "autre fenêtre. Ferme-la, puis relance demo.bat.") from exc
    config.ensure_dirs()


class _Seeder:
    """Drives the fake world day by day and runs real jobs against it."""

    def __init__(self, seed: int, days: int, end: datetime, clock: SimulatedClock):
        self.days = days
        self.end = end
        self.clock = clock
        self.rng = random.Random(f"{seed}:demo-seed")
        self.world = FakeInstagram.demo_world(seed)   # created at the simulated start: older history before it
        self.me_pk = self.world.me_pk
        self.watched_pks: list[str] = []
        self.me_scans = 0

    # -- steps ---------------------------------------------------------------
    def run(self) -> None:
        self._setup()
        for day in range(1, self.days + 1):
            self._simulate_day(day)
        self._mark_older_events_seen()

    def _setup(self) -> None:
        session = self.world.session()
        session_store.save(session)
        client = self.world.client()
        try:
            me = client.current_user()
            watched = [client.profile_by_username(name) for name in WATCHED]
        finally:
            client.close()
        with db.connection() as conn:
            for profile, is_me in [(me, True), *[(p, False) for p in watched]]:
                self.clock.advance(minutes=self.rng.randint(2, 9))    # profiles added one after the other
                now = util.now_iso()
                accounts.upsert_profile(conn, profile, now)
                accounts.ensure_target(conn, profile.pk, is_me=is_me, auto_scan=True)
                accounts.update_target_from_profile(conn, profile, now)
        self.watched_pks = [p.pk for p in watched]

    def _simulate_day(self, day: int) -> None:
        ago = self.days - day
        jitter = timedelta(minutes=self.rng.randint(-120, 40))
        self.clock.set(self.end - timedelta(days=ago, hours=LAST_SCAN_HOURS_AGO) + jitter)
        self.world.advance_day()
        if ago % ME_EVERY_DAYS == 0:
            self._scan_me()
        for index, pk in enumerate(self.watched_pks):
            if ago % WATCHED_EVERY_DAYS == index + 1:
                self._scan_watched(index, pk, latest=ago == index + 1)
        if day == self.days:
            self._run_job("engagement", self.me_pk, params={"posts": ENGAGEMENT_POSTS})
            self._import_export()

    def _scan_me(self) -> None:
        self.me_scans += 1
        if self.me_scans == 2:
            # Early scan: Instagram asks to slow down once (instant backoff while seeding).
            self.world.inject_error("rate_limited", after_requests=RATE_LIMIT_AFTER_REQUESTS)
        self._run_job("scan", self.me_pk)

    def _scan_watched(self, index: int, pk: str, *, latest: bool) -> None:
        if latest and index == 0:
            # lea.voyages: her latest scan is cut short by Instagram -> "incomplete".
            self.world.inject_error("truncate", after_requests=TRUNCATE_AFTER_PAGES)
        if latest and index == 1:
            # studio.pixel: many followers vanish at once -> "suspicious", left unconfirmed.
            hidden = self._hide_followers(pk)
            try:
                self._run_job("scan", pk)
            finally:
                for follower in hidden:
                    self.world.reactivate(follower)
            return
        self._run_job("scan", pk)

    def _hide_followers(self, pk: str) -> list[str]:
        with db.connection() as conn:
            settings = db.get_settings(conn)
        followers = self.world.followers_of(pk)
        threshold = max(int(settings["suspicious_loss_min"]),
                        math.ceil(float(settings["suspicious_loss_ratio"]) * len(followers)))
        protected = {self.me_pk, *self.watched_pks}
        pool = sorted(f for f in followers if f not in protected)
        hidden = self.rng.sample(pool, min(len(pool), threshold + SUSPICIOUS_MARGIN))
        for follower in hidden:
            self.world.deactivate(follower)
        return hidden

    def _import_export(self) -> None:
        date = util.utcnow().strftime("%Y-%m-%d")
        name = f"instagram-{self.world.account(self.me_pk).username}-{date}-demo.zip"
        export_import.import_export(self.world.build_export_zip(), name)

    def _mark_older_events_seen(self) -> None:
        """Only the changes of each profile's latest scan stay "new", as for a regular user."""
        with db.connection() as conn:
            for row in conn.execute("SELECT pk FROM targets").fetchall():
                latest = diff.latest_baseline(conn, row["pk"])
                if latest is None:
                    continue
                seen = conn.execute("SELECT COALESCE(MAX(id), 0) FROM events WHERE target_pk = ? AND scan_id < ?",
                                    (row["pk"], latest)).fetchone()[0]
                conn.execute("UPDATE targets SET last_seen_event_id = ? WHERE pk = ?", (seen, row["pk"]))

    # -- jobs ----------------------------------------------------------------
    def _client(self, ctx, session: Session) -> IGClient:
        transport = _TimedTransport(self.world.transport(), self.clock, self.rng)
        return IGClient(self.world.session(), pacer=Pacer.instant(is_cancelled=ctx.is_cancelled),
                        transport=transport)

    def _run_job(self, kind: str, pk: str, *, params: dict | None = None) -> dict:
        with db.connection() as conn:
            job_id = jobs.create_job(conn, kind, pk, params=params, trigger="demo", status="running")
        # The connection is closed (committed) before running: run_job opens its own.
        job = jobs.run_job(job_id, client_factory=self._client, session_loader=self.world.session)
        if job["status"] != "done":
            log.warning("Demo seeding: job %s (%s) ended %s: %s", job_id, kind, job["status"], job["error"])
        self.clock.advance(minutes=self.rng.randint(1, 4))
        return job


def _stats(days: int) -> dict[str, Any]:
    with db.connection() as conn:
        def count(sql: str) -> int:
            return int(conn.execute(sql).fetchone()[0])

        return {
            "days": days,
            "scans": count("SELECT COUNT(*) FROM scans"),
            "complete": count("SELECT COUNT(*) FROM scans WHERE status = 'complete' AND suspicious = 0"),
            "incomplete": count("SELECT COUNT(*) FROM scans WHERE status = 'incomplete'"),
            "suspicious": count("SELECT COUNT(*) FROM scans WHERE suspicious = 1"),
            "failed": count("SELECT COUNT(*) FROM scans WHERE status IN ('failed', 'cancelled')"),
            "events": count("SELECT COUNT(*) FROM events"),
            "engagement_runs": count("SELECT COUNT(*) FROM engagement_runs WHERE status = 'complete'"),
            "imports": count("SELECT COUNT(*) FROM export_imports"),
        }
