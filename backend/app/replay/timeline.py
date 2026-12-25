"""
One cached race, merged into a single time-ordered event stream.

Replay needs one question answered cheaply and exactly: *what was known by
race time t?* So every endpoint is flattened into one sorted list of events,
each stamped with the instant live polling could first have seen it. For a lap
that is when it finished: the archive's row is dated when the lap began, but
its `lap_duration` did not exist yet.
"""
from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from operator import attrgetter
from statistics import median
from typing import Dict, List, Optional, Sequence, Set, Tuple, Type
import logging

from app.config import config
from app.replay.events import (
    Event,
    IntervalEvent,
    LapCompletedEvent,
    PitEvent,
    PositionEvent,
    RetirementEvent,
    RowEvent,
    StintEvent,
)
from app.replay.manifest import PlaybackSummary
from app.replay.store import SessionArchive
from app.replay.track_status import track_status_events
from app.state import parse_openf1_timestamp

logger = logging.getLogger(__name__)

# Assumed lap length when a race has no completed laps to take it from.
DEFAULT_LAP_S = 90.0


@dataclass
class Timeline:
    """Every event of one race, sorted, with the bounds replay runs between."""
    session_key: int
    start: datetime
    end: datetime
    events: List[Event]
    drivers: Set[int] = field(default_factory=set)
    # Each driver's last position and gap from before `start`. /position emits
    # only on change, so a car holding its grid slot may have no event for
    # many minutes, yet a live poll at the start would return its grid row.
    carried: List[Event] = field(default_factory=list)

    @property
    def duration(self) -> timedelta:
        return self.end - self.start

    def events_until(self, moment: datetime, skip: int = 0) -> List[Event]:
        """Events known by race time `moment`, leaving out the first `skip`."""
        stop = bisect_right(self.events, moment, lo=skip, key=attrgetter("at"))
        return self.events[skip:stop]

    def quiet_periods(
        self, threshold_s: Optional[float] = None
    ) -> List[Tuple[datetime, datetime]]:
        """
        Stretches with no events at all, longer than `threshold_s`.

        A red flag empties the feed for up to an hour. At race speed that is a
        frozen screen, so the broadcast compresses these.
        """
        gap = timedelta(seconds=config.REPLAY_QUIET_GAP_S if threshold_s is None else threshold_s)
        moments = [self.start] + [event.at for event in self.events]
        return [(a, b) for a, b in zip(moments, moments[1:]) if b - a > gap]


def build_timeline(archive: SessionArchive) -> Timeline:
    """Merge a cached session's endpoints into one time-ordered stream."""
    placed = [row for row in archive.rows("position") if row.get("position") is not None]
    running = (
        _dated_events(PositionEvent, placed)
        + _dated_events(IntervalEvent, archive.rows("intervals"))
    )
    laps = _lap_events(archive.rows("laps"))
    events: List[Event] = [
        *running,
        *laps,
        *_stint_events(archive.rows("stints"), laps),
        *_dated_events(PitEvent, archive.rows("pit")),
    ]

    start = _race_start(archive, laps, events)
    # The race ends with the last news of a car. Marshals go on showing and
    # clearing flags for minutes after that, to an empty track.
    end = max(event.at for event in events)
    events += track_status_events(archive.rows("race_control"), start, laps)
    events += _retirement_events(archive, running, laps, end)
    events.sort(key=attrgetter("sort_key"))

    # Rows from before lights out (formation lap, grid) would replay as
    # minutes of a stationary grid, so only the state they left is kept.
    timeline = Timeline(
        session_key=archive.session_key,
        start=start,
        end=end,
        events=[event for event in events if start <= event.at <= end],
        drivers={event.driver_number for event in running},
        carried=_carried_rows([event for event in events if event.at < start]),
    )
    logger.info(
        "Timeline for %s: %d events over %.0f minutes, %d drivers, %d quiet period(s)",
        archive.session_key, len(timeline.events), timeline.duration.total_seconds() / 60,
        len(timeline.drivers), len(timeline.quiet_periods()),
    )
    return timeline


def playback_summary(timeline: Timeline) -> PlaybackSummary:
    """What the broadcast schedule needs from this race, under the current settings."""
    return PlaybackSummary(
        start=timeline.start,
        end=timeline.end,
        quiet_periods=timeline.quiet_periods(),
        quiet_gap_s=config.REPLAY_QUIET_GAP_S,
        retirement_laps=config.REPLAY_RETIREMENT_LAPS,
    )


# --------------------------------------------------------------------------
# Where the race starts
# --------------------------------------------------------------------------

def _race_start(
    archive: SessionArchive,
    laps: Sequence[LapCompletedEvent],
    events: Sequence[Event],
) -> datetime:
    """
    Lights out: the first completed lap 1, minus its own duration.

    `date_start` is when the timing feed opens, usually before the formation
    lap. The later of the two wins, so a replay never opens on a stationary
    grid, nor before the data does.
    """
    date_start = archive.manifest.date_start

    opening_laps = [event for event in laps if event.lap_number == 1]
    if opening_laps:
        first = min(opening_laps, key=attrgetter("at"))
        lights_out = first.at - timedelta(seconds=first.lap_duration_s)
        return max(lights_out, date_start) if date_start else lights_out

    if date_start is not None:
        return date_start
    if events:
        return min(event.at for event in events)
    raise ValueError(f"session {archive.session_key} has no events to replay")


def _carried_rows(before_start: Sequence[Event]) -> List[Event]:
    """The last position and interval event per driver, given sorted events."""
    latest = {
        (event.kind, event.driver_number): event
        for event in before_start if event.kind in ("position", "interval")
    }
    return sorted(latest.values(), key=attrgetter("sort_key"))


# --------------------------------------------------------------------------
# Per-endpoint builders
# --------------------------------------------------------------------------

def _dated_events(event_type: Type[RowEvent], rows: Sequence[Dict]) -> List[RowEvent]:
    """Rows that carry their own timestamp. Undated or driverless ones are dropped."""
    events = []
    for row in rows:
        at = parse_openf1_timestamp(row.get("date"))
        driver = row.get("driver_number")
        if at is not None and driver is not None:
            events.append(event_type(at=at, driver_number=driver, row=row))
    return events


def _lap_events(rows: Sequence[Dict]) -> List[LapCompletedEvent]:
    """
    A lap enters the stream when it *finishes*, at `date_start + lap_duration`.

    A lap with no `lap_duration` never finished (a red flag, a retirement) and
    gives no event. One with no `date_start`, common on lap 1, began when the
    driver's previous lap ended; without that it cannot be placed either.
    """
    events = []
    previous_end: Dict[int, Optional[datetime]] = {}
    for row in sorted(rows, key=lambda r: r.get("lap_number") or 0):
        driver = row.get("driver_number")
        if driver is None:
            continue

        duration = row.get("lap_duration")
        if duration is None:
            # An unfinished lap has no end for the next one to start from.
            previous_end[driver] = None
            continue

        start = parse_openf1_timestamp(row.get("date_start")) or previous_end.get(driver)
        if start is None:
            continue

        end = start + timedelta(seconds=float(duration))
        events.append(LapCompletedEvent(
            at=end,
            driver_number=driver,
            row=row,
            lap_number=row.get("lap_number") or 0,
            lap_duration_s=float(duration),
        ))
        previous_end[driver] = end
    return events


def _stint_events(
    rows: Sequence[Dict], laps: Sequence[LapCompletedEvent]
) -> List[StintEvent]:
    """
    A stint begins when its first lap begins.

    `stints` carries lap numbers, not timestamps, so that is when the lap
    before `lap_start` ended. An opening stint has no lap before it and is
    known from its first lap completing instead.
    """
    lap_end = {(event.driver_number, event.lap_number): event.at for event in laps}

    events = []
    for row in rows:
        driver, lap_start = row.get("driver_number"), row.get("lap_start")
        if driver is None or lap_start is None:
            continue
        at = lap_end.get((driver, lap_start - 1)) or lap_end.get((driver, lap_start))
        if at is not None:
            events.append(StintEvent(at=at, driver_number=driver, row=row))
    return events


def _chequered_flag(archive: SessionArchive) -> Optional[datetime]:
    """When the race was flagged off, or None if the cache does not say."""
    shown = (
        parse_openf1_timestamp(row.get("date")) for row in archive.rows("race_control")
        if row.get("flag") == "CHEQUERED"
    )
    return min((at for at in shown if at is not None), default=None)


def _retirement_events(
    archive: SessionArchive,
    running: Sequence[RowEvent],
    laps: Sequence[LapCompletedEvent],
    end: datetime,
) -> List[RetirementEvent]:
    """
    Drivers whose position and gap rows stop before the race does.

    Either of two signals is enough: `session_result` says the car did not
    finish, or it has been silent for REPLAY_RETIREMENT_LAPS laps. Silence stops
    counting at the chequered flag, since finishers park and go quiet too.
    """
    flag = _chequered_flag(archive)
    racing_until = min(flag, end) if flag else end
    typical_lap = median(event.lap_duration_s for event in laps) if laps else DEFAULT_LAP_S
    grace = timedelta(seconds=typical_lap * config.REPLAY_RETIREMENT_LAPS)

    last_seen: Dict[int, datetime] = {}
    for event in running:
        last_seen[event.driver_number] = max(event.at, last_seen.get(event.driver_number, event.at))

    did_not_finish = {
        row.get("driver_number") for row in archive.rows("session_result")
        if row.get("dnf") or row.get("dns") or row.get("dsq")
    }

    retirements = []
    for driver, seen_at in sorted(last_seen.items()):
        deadline = seen_at + grace
        if driver in did_not_finish or deadline < racing_until:
            retirements.append(RetirementEvent(
                at=min(deadline, end),
                driver_number=driver,
                reason="classified DNF" if driver in did_not_finish else "no data",
            ))
    return retirements
