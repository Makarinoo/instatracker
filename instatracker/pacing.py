"""Request pacing: human-like random delays between Instagram requests, interruptible sleeps."""
from __future__ import annotations

import math
import random
import time
from typing import Callable

from . import config
from .errors import Cancelled

_SLICE = 0.25  # seconds; granularity of cancellation checks while sleeping


class Pacer:
    """Call :meth:`wait` before every Instagram request.

    No delay before the first request; then ``uniform(min_delay, max_delay)``
    from ``config.SPEED_PRESETS[speed]``, plus ``uniform(pause_min, pause_max)``
    every ``burst`` requests. Every sleep is sliced so that a cancellation is
    noticed within ``_SLICE`` seconds (raises ``errors.Cancelled``).
    """

    def __init__(self, speed: str = "normal", *, sleep: Callable[[float], None] = time.sleep,
                 is_cancelled: Callable[[], bool] = lambda: False, rng: random.Random | None = None):
        self.speed = speed if speed in config.SPEED_PRESETS else "normal"
        self.preset = config.SPEED_PRESETS[self.speed]
        self._sleep = sleep
        self._is_cancelled = is_cancelled
        self._rng = rng or random.Random()
        self._instant = False
        self._fixed: float | None = None
        self._max_sleep: float | None = None
        self.requests = 0

    @classmethod
    def instant(cls, *, is_cancelled: Callable[[], bool] = lambda: False) -> "Pacer":
        """No delay at all (tests, demo seeding); sleep() returns immediately."""
        pacer = cls("normal", is_cancelled=is_cancelled)
        pacer._instant = True
        return pacer

    @classmethod
    def fixed(cls, delay: float, *, is_cancelled: Callable[[], bool] = lambda: False) -> "Pacer":
        """Constant small delay per request; sleep(s) sleeps at most 2 s (demo mode)."""
        pacer = cls("normal", is_cancelled=is_cancelled)
        pacer._fixed = max(0.0, float(delay))
        pacer._max_sleep = 2.0
        return pacer

    # ------------------------------------------------------------------ #
    def check(self) -> None:
        if self._is_cancelled():
            raise Cancelled()

    def next_delay(self) -> float:
        """Delay to apply before the upcoming request."""
        if self._instant or self.requests == 0:
            return 0.0
        if self._fixed is not None:
            return self._fixed
        p = self.preset
        delay = self._rng.uniform(p["min_delay"], p["max_delay"])
        if p["burst"] and self.requests % p["burst"] == 0:
            delay += self._rng.uniform(p["pause_min"], p["pause_max"])
        return delay

    def wait(self) -> None:
        self.check()
        delay = self.next_delay()
        self.requests += 1
        if delay > 0:
            self._interruptible(delay, None)

    def sleep(self, seconds: float, on_tick: Callable[[float], None] | None = None) -> None:
        """Interruptible sleep; on_tick(remaining_seconds) is called about once per second."""
        if self._instant:
            self.check()
            if on_tick is not None:
                on_tick(0.0)
            return
        if self._max_sleep is not None:
            seconds = min(seconds, self._max_sleep)
        self._interruptible(float(seconds), on_tick)

    def _interruptible(self, seconds: float, on_tick: Callable[[float], None] | None) -> None:
        remaining = seconds
        last_whole: int | None = None
        while remaining > 1e-9:
            self.check()
            if on_tick is not None:
                whole = math.ceil(remaining)
                if whole != last_whole:
                    last_whole = whole
                    on_tick(remaining)
            step = min(_SLICE, remaining)
            self._sleep(step)
            remaining -= step
        self.check()
        if on_tick is not None:
            on_tick(0.0)
