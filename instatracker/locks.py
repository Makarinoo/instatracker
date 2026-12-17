"""Cross-process worker lock: only one process talks to Instagram at a time.

The server's job worker (jobs.JobManager) and the scheduled-task process
(scheduled_run) both hold this lock while they run a job. It is an OS-level
lock on the first byte of ``config.lock_path()``:

- Windows: ``msvcrt.locking`` (the file is opened 'a+', position 0, 1 byte);
- elsewhere: ``fcntl.flock`` (per open file, so two instances exclude each other).

The OS drops the lock when the process dies, so a crashed process never leaves
a stale lock behind and no PID probing is needed (on Windows ``os.kill(pid, 0)``
would terminate the probed process — never do that).
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from typing import IO

from . import config

if sys.platform == "win32":
    import msvcrt

    def _lock(f: IO[bytes]) -> None:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)

    def _unlock(f: IO[bytes]) -> None:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)

else:  # pragma: no cover - exercised on POSIX only
    import fcntl

    def _lock(f: IO[bytes]) -> None:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(f: IO[bytes]) -> None:
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)


POLL_INTERVAL = 0.5  # seconds between two attempts of a blocking acquire


class WorkerLock:
    """Exclusive lock shared by every InstaTracker process using the same data directory.

    ``path`` defaults to ``config.lock_path()``, resolved at each acquire (the
    data directory can be switched at runtime by demo mode and tests).
    Acquiring an already held instance returns True; releasing a free one is a no-op.
    """

    def __init__(self, path: Path | None = None):
        self._path = Path(path) if path is not None else None
        self._file: IO[bytes] | None = None
        self._guard = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path if self._path is not None else config.lock_path()

    @property
    def held(self) -> bool:
        return self._file is not None

    def acquire(self, *, blocking: bool = False, timeout: float | None = None) -> bool:
        """Try to take the lock. Non-blocking: one attempt. Blocking: retry every
        POLL_INTERVAL seconds until it succeeds or `timeout` seconds have passed
        (None = wait forever). Returns True when the lock is held."""
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        while True:
            if self._try_acquire():
                return True
            if not blocking:
                return False
            if deadline is None:
                time.sleep(POLL_INTERVAL)
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(POLL_INTERVAL, remaining))

    def release(self) -> None:
        with self._guard:
            f, self._file = self._file, None
            if f is None:
                return
            try:
                _unlock(f)
            except OSError:
                pass  # closing the file releases the lock anyway
            finally:
                f.close()

    def __enter__(self) -> "WorkerLock":
        self.acquire(blocking=True)
        return self

    def __exit__(self, *exc) -> None:
        self.release()

    # ------------------------------------------------------------------ #
    def _try_acquire(self) -> bool:
        with self._guard:
            if self._file is not None:
                return True
            path = self.path
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                f = open(path, "a+b")
            except OSError:
                return False
            try:
                _lock(f)
            except OSError:
                f.close()
                return False
            self._file = f
            return True
