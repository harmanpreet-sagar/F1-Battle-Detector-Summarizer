"""
Time injection.

The pipeline asks a Clock what time it is instead of calling datetime.now().
Under replay the answer is race time, which may be a year in the past and run
faster than the wall.

Two rules hold everywhere downstream of this module:

1. Wall time is only read through `utcnow()`.
2. Every datetime is timezone-aware UTC. Subtracting a naive one raises
   TypeError, and under replay that would be a crash mid-race.
"""
from datetime import datetime, timedelta, timezone
from typing import Protocol, runtime_checkable


def utcnow() -> datetime:
    """Wall-clock now, timezone-aware UTC."""
    return datetime.now(timezone.utc)


def ensure_utc(value: datetime) -> datetime:
    """
    Coerce a datetime to timezone-aware UTC.

    A naive value is taken as UTC, not local: the only ones reaching this
    system are OpenF1 timestamps that omitted their offset, and those are UTC.
    """
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


@runtime_checkable
class Clock(Protocol):
    """Anything that can answer "what time is it" in timezone-aware UTC."""

    def now(self) -> datetime:
        ...


class WallClock:
    """Real time. Used by live mode and by anything reporting on the server."""

    def now(self) -> datetime:
        return utcnow()


class ReplayClock:
    """
    Race time, moved explicitly by whoever is driving the replay.

    A replay source sets it to the race time of the tick it is about to hand
    over, so detection, eviction and confidence scoring all see the instant the
    data came from, however fast the race is being played.
    """

    def __init__(self, start: datetime):
        self._now = ensure_utc(start)

    def now(self) -> datetime:
        return self._now

    def set(self, value: datetime) -> None:
        """Jump to an absolute race time."""
        self._now = ensure_utc(value)

    def advance(self, delta: timedelta) -> None:
        """Move forward (or back, with a negative delta) by a duration."""
        self._now = self._now + delta
