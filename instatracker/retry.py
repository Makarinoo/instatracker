"""Retry helper for Instagram calls made inside jobs.

When Instagram rate-limits us (or the network drops), wait — interruptibly,
with a countdown shown in the job progress — then retry the same call.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Callable, TypeVar

from . import config, util
from .errors import NetworkError, RateLimited

T = TypeVar("T")

NETWORK_BACKOFF: tuple[int, ...] = (10, 30, 90)


def format_duration(seconds: float) -> str:
    """French short duration: '45 s', '2 min', '1 min 30 s', '1 h 05'."""
    s = max(0, int(round(seconds)))
    if s < 60:
        return f"{s} s"
    if s < 3600:
        m, rest = divmod(s, 60)
        return f"{m} min" if rest == 0 else f"{m} min {rest:02d} s"
    h, rest = divmod(s, 3600)
    return f"{h} h {rest // 60:02d}"


def call_with_backoff(ctx, fn: Callable[..., T], *args, **kwargs) -> T:
    """Call ``fn(*args, **kwargs)``; on RateLimited / NetworkError wait and retry.

    ``ctx`` is a job context (see docs/SPEC.md "JobContext"): it must provide
    ``ctx.pacer.sleep(seconds, on_tick)`` (raises errors.Cancelled) and
    ``ctx.progress(**fields)``. The last error is re-raised once the backoff
    schedule is exhausted (config.RATE_LIMIT_BACKOFF / NETWORK_BACKOFF).
    """
    rate_attempt = 0
    net_attempt = 0
    while True:
        try:
            result = fn(*args, **kwargs)
        except RateLimited as exc:
            if rate_attempt >= len(config.RATE_LIMIT_BACKOFF):
                raise
            wait = max(float(config.RATE_LIMIT_BACKOFF[rate_attempt]), float(exc.retry_after or 0))
            rate_attempt += 1
            _wait(ctx, wait, "Instagram demande de ralentir — reprise automatique dans {}.")
        except NetworkError:
            if net_attempt >= len(NETWORK_BACKOFF):
                raise
            wait = float(NETWORK_BACKOFF[net_attempt])
            net_attempt += 1
            _wait(ctx, wait, "Connexion à Instagram perdue — nouvel essai dans {}.")
        else:
            if rate_attempt or net_attempt:
                ctx.progress(message=None, wait_until=None)
            return result


def _wait(ctx, seconds: float, template: str) -> None:
    until = util.to_iso(util.utcnow() + timedelta(seconds=seconds))

    def tick(remaining: float) -> None:
        ctx.progress(message=template.format(format_duration(remaining)), wait_until=until)

    tick(seconds)
    ctx.pacer.sleep(seconds, on_tick=tick)
