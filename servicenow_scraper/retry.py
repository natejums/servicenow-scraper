"""Retry policy: which responses are worth repeating, and how long to wait.

These are deliberately pure functions with no clock and no sleeping, so the
backoff schedule can be asserted exactly in tests.
"""

from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

DEFAULT_BACKOFF_BASE = 0.5
DEFAULT_BACKOFF_CAP = 30.0

#: Upper bound applied to a server-supplied ``Retry-After``. The header is
#: honoured, but a misconfigured gateway asking for an hour should not hang a
#: CLI invocation for an hour.
DEFAULT_MAX_RETRY_AFTER = 60.0

TOO_MANY_REQUESTS = 429


def is_retryable(status: int) -> bool:
    """True for statuses where repeating the identical GET may succeed.

    That is 429 (rate limited) and any 5xx (server-side fault). Every 4xx other
    than 429 is a client mistake - bad credentials, bad table, bad query - and
    retrying it only wastes the user's time.
    """
    return status == TOO_MANY_REQUESTS or 500 <= status <= 599


def compute_backoff(
    attempt: int,
    *,
    base: float = DEFAULT_BACKOFF_BASE,
    cap: float = DEFAULT_BACKOFF_CAP,
) -> float:
    """Exponential backoff for a zero-indexed retry ``attempt``.

    With the defaults the schedule is 0.5s, 1s, 2s, 4s, 8s ... capped at 30s:

    >>> [compute_backoff(n) for n in range(5)]
    [0.5, 1.0, 2.0, 4.0, 8.0]

    No jitter is applied. This is a single-process CLI making sequential
    requests, so there is no fleet of clients to de-synchronise.
    """
    if attempt < 0:
        raise ValueError("attempt must be >= 0")
    if base <= 0:
        raise ValueError("base must be > 0")
    delay = base * (2**attempt)
    return float(min(delay, cap))


def parse_retry_after(
    value: str | None,
    *,
    now: datetime | None = None,
    max_delay: float = DEFAULT_MAX_RETRY_AFTER,
) -> float | None:
    """Interpret a ``Retry-After`` header value as a number of seconds.

    Handles both forms defined by RFC 9110 - delay-seconds and HTTP-date - and
    returns ``None`` for anything unparseable, so the caller can fall back to
    its own backoff schedule. A date in the past yields ``0.0``. The result is
    clamped to ``max_delay``.
    """
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None

    try:
        seconds = float(int(text))
    except ValueError:
        seconds = None

    if seconds is None:
        try:
            when = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            return None
        if when is None:
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        reference = now or datetime.now(timezone.utc)
        if reference.tzinfo is None:
            reference = reference.replace(tzinfo=timezone.utc)
        seconds = (when - reference).total_seconds()

    if seconds < 0:
        return 0.0
    return float(min(seconds, max_delay))


__all__ = [
    "DEFAULT_BACKOFF_BASE",
    "DEFAULT_BACKOFF_CAP",
    "DEFAULT_MAX_RETRY_AFTER",
    "compute_backoff",
    "is_retryable",
    "parse_retry_after",
]
