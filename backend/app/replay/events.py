"""
What a race's timeline is made of: things the pipeline could know, and when.

Events that come from OpenF1 keep the raw row. Replay hands those rows to the
pipeline as they are, which is why the pipeline cannot tell replay from live.
"""
from dataclasses import dataclass, field
from datetime import datetime
from typing import ClassVar, Dict, Tuple

# Order applied to events sharing a timestamp. A tick is every event up to t,
# so this never changes what the pipeline sees; it makes the stream the same
# on every build.
_KIND_ORDER = {
    kind: order for order, kind in enumerate(
        ("track_status", "retirement", "stint", "pit", "lap", "position", "interval")
    )
}


@dataclass(frozen=True)
class Event:
    """Something the pipeline could first know at race time `at`."""
    at: datetime
    kind: ClassVar[str]

    @property
    def sort_key(self) -> Tuple[datetime, int, int]:
        return (self.at, _KIND_ORDER[self.kind], getattr(self, "driver_number", 0))


@dataclass(frozen=True)
class RowEvent(Event):
    """One driver's OpenF1 row becoming visible."""
    driver_number: int
    row: Dict = field(repr=False)


class PositionEvent(RowEvent):
    kind = "position"


class IntervalEvent(RowEvent):
    kind = "interval"


class StintEvent(RowEvent):
    kind = "stint"


class PitEvent(RowEvent):
    kind = "pit"


@dataclass(frozen=True)
class LapCompletedEvent(RowEvent):
    lap_number: int
    lap_duration_s: float
    kind: ClassVar[str] = "lap"


@dataclass(frozen=True)
class TrackStatusEvent(Event):
    status: str  # green | yellow | red | sc | vsc
    kind: ClassVar[str] = "track_status"


@dataclass(frozen=True)
class RetirementEvent(Event):
    """
    A driver replay should stop showing.

    A retired car's rows simply stop. Without this its last position and gap
    would stay in the running order, inventing battles against a parked car.
    """
    driver_number: int
    reason: str
    kind: ClassVar[str] = "retirement"
