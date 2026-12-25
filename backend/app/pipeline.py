"""
The pipeline that turns one poll of race data into detected battles.

A RacePipeline owns its own driver state, detector and clock, so a replay, a
batch analysis and the live API can run in one process without touching each
other.
"""
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, FrozenSet, List, Optional

from app.battle import BattleDetector, PairReading, measure_pairs
from app.clock import Clock
from app.models import Battle, DriverState
from app.state import StateManager

logger = logging.getLogger(__name__)


@dataclass
class TickData:
    """
    One poll's worth of OpenF1 rows, whether polled live or read from a cache.

    `reset`, `retired`, `stints` and `pit_stops` are filled in by replay only:
    live polling learns of a new race from the session poll, and does not fetch
    the rest.
    """
    positions: List[Dict] = field(default_factory=list)
    intervals: List[Dict] = field(default_factory=list)
    drivers_info: Dict[int, Dict] = field(default_factory=dict)
    laps: Dict[int, List[Dict]] = field(default_factory=dict)
    track_status: Optional[str] = None
    # Drop everything accumulated so far before folding this tick in: it is
    # the first tick of a new race, or of the same race starting over.
    reset: bool = False
    # Drivers no longer running. Their last row would otherwise hold a place
    # in the running order for the rest of the race, inventing battles
    # against a car that is in the garage.
    retired: FrozenSet[int] = frozenset()
    # Each driver's current /stints row, and their pit stops so far from /pit.
    stints: Dict[int, Dict] = field(default_factory=dict)
    pit_stops: Dict[int, int] = field(default_factory=dict)
    # The championship year, which decides the rules the wording describes:
    # DRS until 2025, Overtake Mode from 2026.
    season: Optional[int] = None


class RacePipeline:
    """StateManager + BattleDetector for one race, driven by one clock."""

    def __init__(self, clock: Clock, name: str = "pipeline"):
        self.name = name
        self.clock = clock
        self.state = StateManager()
        self.detector = BattleDetector()
        self._track_status: Optional[str] = None
        self._season: Optional[int] = None

    # -- writing --------------------------------------------------------

    def ingest(self, tick: TickData) -> None:
        """Fold one poll's worth of data into driver state."""
        if tick.reset:
            self.reset()
        self._track_status = tick.track_status
        if tick.season is not None:
            self._season = tick.season

        for driver_number in tick.retired:
            self.state.drop_driver(driver_number)

        if tick.positions:
            self.state.update_from_openf1_positions(
                tick.positions,
                tick.drivers_info,
                intervals=tick.intervals,
                laps=tick.laps,
                stints=tick.stints,
                pit_stops=tick.pit_stops,
                now=self.clock.now(),
            )

    def detect(self) -> List[Battle]:
        """
        Run detection over current state and cache the result.

        Call it once per ingest, not once per HTTP request (see BattleDetector).
        """
        driver_states = self.state.get_all_current_states()
        # Nothing has arrived yet. Once it has, an empty order still goes through
        # detection, or the last battles would stay on show.
        if not driver_states and self.detected_at is None:
            return []

        battles = self.detector.detect(
            driver_states,
            self._driver_histories(),
            self._track_status,
            now=self.clock.now(),
            season=self._season,
        )
        logger.debug(
            f"[{self.name}] {len(battles)} battles shown, "
            f"{self.detector.tracked_count} tracked"
        )
        return battles

    def reset(self) -> None:
        """
        Drop everything accumulated for the previous session.

        Carried across a session change, it would produce battles from gaps
        measured in a different race.
        """
        self.state.clear()
        self.detector.reset()
        self._track_status = None
        self._season = None

    # -- read-only views used by the API and the analyzer ---------------

    def _driver_histories(self) -> Dict[int, List[DriverState]]:
        return {
            driver.driver_number: self.state.get_history(driver.driver_number)
            for driver in self.state.get_all_current_states()
        }

    def pair_readings(self) -> List[PairReading]:
        """
        Every close pair as of the last ingest, including those too tame to show.

        Unlike `detect`, this skips the stability filter and changes nothing.
        """
        return measure_pairs(
            self.current_states(), self._driver_histories(), self._track_status
        )

    def current_states(self) -> List[DriverState]:
        return self.state.get_all_current_states()

    def latest_battles(self) -> List[Battle]:
        return self.detector.latest_battles

    @property
    def detected_at(self) -> Optional[datetime]:
        return self.detector.detected_at

    @property
    def track_status(self) -> Optional[str]:
        return self._track_status

    def driver_info(self, driver_number: int) -> Optional[Dict]:
        return self.state.get_driver_info(driver_number)
