"""
One cached race, stepped on the live poll grid.

Replay answers what live polling asks - "what would OpenF1 return at race time
t?" - on a fixed grid: tick k is always at `start + k * tick_s`. That is what
lets a pipeline rebuilt from the last few dozen ticks line up with one that
has run from the start: both see exactly the same instants.

Each tick carries the latest position and interval row per driver as of t.
Laps refresh on live's slower cadence, so replay never knows a lap time before
live could have.

Nothing here sleeps. Pacing to the wall clock belongs to app/sources/replay.py.
"""
from bisect import bisect_right
from collections import defaultdict, deque
from datetime import datetime, timedelta
from operator import attrgetter
from typing import Deque, Dict, Iterator, List, Optional, Set, Tuple
import math

from app.clock import ensure_utc
from app.config import config
from app.pipeline import RacePipeline, TickData
from app.replay.events import Event, LapCompletedEvent
from app.replay.store import SessionArchive
from app.replay.timeline import build_timeline

_event_time = attrgetter("at")


def laps_refresh_ticks(tick_s: float) -> int:
    """
    Ticks between lap refreshes: the first tick at least POLL_LAPS_INTERVAL_S
    after the last one, which is when LiveSource would fetch /laps again.
    """
    # The epsilon keeps an exact multiple (10s at a 2s tick) from rounding up.
    return max(1, math.ceil(config.POLL_LAPS_INTERVAL_S / tick_s - 1e-9))


class RaceReplay:
    """A cached race and its tick grid."""

    def __init__(self, archive: SessionArchive):
        self.archive = archive
        self.timeline = build_timeline(archive)
        self.tick_s = config.POLL_POSITIONS_INTERVAL_S
        self.laps_every = laps_refresh_ticks(self.tick_s)
        self.tick_count = int(self.timeline.duration.total_seconds() // self.tick_s) + 1

        self.drivers_info: Dict[int, Dict] = {
            row["driver_number"]: row
            for row in archive.rows("drivers")
            if row.get("driver_number") is not None
        }
        self._status_changes = [e for e in self.timeline.events if e.kind == "track_status"]
        self._leader_laps = self._find_leader_laps()
        self.total_laps = self._find_total_laps()

    def _find_leader_laps(self) -> List[LapCompletedEvent]:
        """
        The first completion of each lap. The leader always has the most
        completed laps, so this needs no running order.
        """
        first: List[LapCompletedEvent] = []
        for event in self.timeline.events:
            if event.kind == "lap" and event.lap_number > (first[-1].lap_number if first else 0):
                first.append(event)
        return first

    def _find_total_laps(self) -> Optional[int]:
        """The winner's lap count, or as far as the cached laps go."""
        classified = [row for row in self.archive.rows("session_result") if row.get("position")]
        winner = min(classified, key=lambda row: row["position"], default={})
        if winner.get("number_of_laps"):
            return winner["number_of_laps"]
        return self._leader_laps[-1].lap_number if self._leader_laps else None

    @property
    def session_key(self) -> int:
        return self.archive.session_key

    @property
    def start(self) -> datetime:
        return self.timeline.start

    def tick_time(self, tick: int) -> datetime:
        return self.start + timedelta(seconds=tick * self.tick_s)

    def tick_at(self, race_time: datetime) -> int:
        """The last tick at or before `race_time`, clamped to the race."""
        elapsed = (ensure_utc(race_time) - self.start).total_seconds()
        return min(self.tick_count - 1, max(0, int(elapsed // self.tick_s)))

    def lap_at(self, race_time: datetime) -> int:
        """The lap the leader is on: their completed laps plus one."""
        index = bisect_right(self._leader_laps, ensure_utc(race_time), key=_event_time)
        lap = self._leader_laps[index - 1].lap_number + 1 if index else 1
        return min(lap, self.total_laps) if self.total_laps else lap

    def track_status_at(self, race_time: datetime) -> str:
        index = bisect_right(self._status_changes, ensure_utc(race_time), key=_event_time)
        return self._status_changes[max(0, index - 1)].status

    def cursor(self) -> "ReplayCursor":
        return ReplayCursor(self)

    def ticks(self, first: int = 0, last: Optional[int] = None) -> Iterator[Tuple[datetime, TickData]]:
        """Ticks `first`..`last` inclusive, the first of them marked `reset`."""
        last = self.tick_count - 1 if last is None else last
        cursor = self.cursor()
        for tick in range(first, last + 1):
            yield self.tick_time(tick), cursor.tick(tick, reset=(tick == first))


class ReplayCursor:
    """
    Walks one race's events forward, holding what is known as of the last tick.

    Ticks must be asked for in increasing order. The first can be anywhere:
    fast-forwarding to it costs a few milliseconds even at the end of a race.
    """

    def __init__(self, replay: RaceReplay):
        self.replay = replay
        self._applied = 0       # how many of the timeline's events are folded in
        self._last_tick = -1
        self._positions: Dict[int, Event] = {}
        self._intervals: Dict[int, Event] = {}
        self._laps: Dict[int, Deque[Dict]] = defaultdict(
            lambda: deque(maxlen=config.BATTLE_PACE_TREND_WINDOW)
        )
        self._laps_snapshot: Dict[int, List[Dict]] = {}
        self._retired: Set[int] = set()
        self._stints: Dict[int, Dict] = {}
        self._pit_stops: Dict[int, int] = {}
        self._track_status: Optional[str] = None    # set by the event at `start`

        for event in replay.timeline.carried:
            self._apply(event)

    def tick(self, tick: int, reset: bool = False) -> TickData:
        if tick <= self._last_tick:
            raise ValueError(f"tick {tick} is not after {self._last_tick}; cursors only go forward")

        refresh = tick - tick % self.replay.laps_every
        if refresh > self._last_tick:
            # This tick reuses laps fetched at `refresh`, so take that
            # snapshot on the way past.
            self._advance_to(refresh)
            self._laps_snapshot = {driver: list(laps) for driver, laps in self._laps.items()}

        self._advance_to(tick)
        self._last_tick = tick

        retired = frozenset(self._retired)
        return TickData(
            positions=[e.row for d, e in self._positions.items() if d not in retired],
            intervals=[e.row for d, e in self._intervals.items() if d not in retired],
            drivers_info=self.replay.drivers_info,
            laps={d: laps for d, laps in self._laps_snapshot.items() if d not in retired},
            track_status=self._track_status,
            reset=reset,
            retired=retired,
            stints={d: row for d, row in self._stints.items() if d not in retired},
            pit_stops=dict(self._pit_stops),
            season=self.replay.archive.manifest.year,
        )

    def _advance_to(self, tick: int) -> None:
        moment = self.replay.tick_time(tick)
        events = self.replay.timeline.events_until(moment, skip=self._applied)
        for event in events:
            self._apply(event)
        self._applied += len(events)

    def _apply(self, event: Event) -> None:
        kind = event.kind
        if kind == "position":
            self._keep_latest(self._positions, event)
        elif kind == "interval":
            self._keep_latest(self._intervals, event)
        elif kind == "lap":
            self._laps[event.driver_number].append(event.row)
        elif kind == "track_status":
            self._track_status = event.status
        elif kind == "retirement":
            self._retired.add(event.driver_number)
        elif kind == "stint":
            self._stints[event.driver_number] = event.row
        elif kind == "pit":
            self._pit_stops[event.driver_number] = self._pit_stops.get(event.driver_number, 0) + 1

    @staticmethod
    def _keep_latest(table: Dict[int, Event], event: Event) -> None:
        # Strictly later only: on a tie the first row stays, as it does in
        # the live client's _latest_by_driver.
        current = table.get(event.driver_number)
        if current is None or event.at > current.at:
            table[event.driver_number] = event


def play(
    pipeline: RacePipeline,
    replay: RaceReplay,
    first: int = 0,
    last: Optional[int] = None,
    detect_from: int = 0,
) -> RacePipeline:
    """
    Run ticks `first`..`last` through `pipeline` without sleeping.

    Ticks before `detect_from` only fill driver history; nothing is detected
    on them. The pipeline's clock must be a ReplayClock: it is moved to each
    tick's race time before the tick is ingested, as a paced source does.
    """
    for index, (moment, tick) in enumerate(replay.ticks(first, last), start=first):
        pipeline.clock.set(moment)
        pipeline.ingest(tick)
        if index >= detect_from:
            pipeline.detect()
    return pipeline
