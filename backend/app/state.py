"""
In-memory state manager for driver states and rolling history.
"""
import logging
from collections import deque
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from app.clock import ensure_utc
from app.config import config
from app.models import DriverState

logger = logging.getLogger(__name__)

# The parts of a DriverState served beside each car in a battle.
DRIVER_INFO_FIELDS = {
    "driver_number", "full_name", "team_name", "name_acronym", "team_colour",
    "tire_compound", "tire_age_laps", "pit_stops_count",
}


def parse_openf1_timestamp(date_str: Optional[str]) -> Optional[datetime]:
    """
    Parse an OpenF1 ISO timestamp into timezone-aware UTC.

    Not every OpenF1 row carries an offset; normalising here means nothing
    downstream has to handle a naive value.
    """
    if not date_str:
        return None
    try:
        return ensure_utc(datetime.fromisoformat(date_str.replace('Z', '+00:00')))
    except ValueError:
        logger.warning(f"Unparseable OpenF1 timestamp: {date_str!r}")
        return None


def parse_gap(value: Any) -> Optional[float]:
    """
    Coerce an OpenF1 gap field to seconds.

    /intervals reports lapped cars as strings like "+1 LAP", and the leader's
    own interval is null. Neither is a gap in seconds, so both become None.
    """
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _tyre(
    stint: Optional[Dict], driver_laps: List[Dict]
) -> Tuple[Optional[str], Optional[int]]:
    """
    (compound, age in laps) from the current stint, or (None, None).

    Age is the tyre's age when fitted plus the laps run on it. The lap being
    run now is the last completed one plus one, and a stint that starts on
    lap n has done no laps on lap n.
    """
    if not stint:
        return None, None
    compound = stint.get("compound")
    lap_start = stint.get("lap_start")
    if lap_start is None:
        return compound, None
    completed = driver_laps[-1].get("lap_number") if driver_laps else None
    current = (completed or 0) + 1
    age = (stint.get("tyre_age_at_start") or 0) + max(0, current - lap_start)
    return compound, age


def _confidence(
    position_at: datetime, gap_at: Optional[datetime], now: datetime
) -> str:
    """
    How far to trust a driver's data, from the age of their freshest row.

    Freshest, not the position row's: /position emits only when a car changes
    place, so a car holding P5 for ten minutes has an old row that is
    unchanged, not stale.
    """
    # A gap that has missed several refreshes can't support a closing rate,
    # even if the position row is fresh.
    if gap_at and (now - gap_at).total_seconds() > config.INTERVAL_STALE_THRESHOLD_S:
        return "low"

    freshest = max(position_at, gap_at) if gap_at else position_at
    age_s = (now - freshest).total_seconds()
    if age_s < config.DATA_CONFIDENCE_MEDIUM_S:
        return "high"
    if age_s < config.DATA_STALE_THRESHOLD_S:
        return "medium"
    return "low"


class StateManager:
    """The latest state and rolling history of every driver in one race."""

    def __init__(self):
        self.current_state: Dict[int, DriverState] = {}
        self.history: Dict[int, deque] = {}

    # -- reading --------------------------------------------------------

    def get_current_state(self, driver_number: int) -> Optional[DriverState]:
        return self.current_state.get(driver_number)

    def get_all_current_states(self) -> List[DriverState]:
        return list(self.current_state.values())

    def get_history(self, driver_number: int) -> List[DriverState]:
        """A driver's recent states, oldest first."""
        return list(self.history.get(driver_number, []))

    def get_driver_info(self, driver_number: int) -> Optional[Dict]:
        """Who a driver is, plus their tyres and stops, for the battles route."""
        state = self.get_current_state(driver_number)
        if state is None:
            return None
        return state.model_dump(include=DRIVER_INFO_FIELDS)

    # -- writing --------------------------------------------------------

    def update_driver_state(self, driver_state: DriverState) -> None:
        """Make this the driver's current state and append it to their history."""
        driver_number = driver_state.driver_number
        self.current_state[driver_number] = driver_state
        if driver_number not in self.history:
            self.history[driver_number] = deque(maxlen=config.HISTORY_MAX_LEN)
        self.history[driver_number].append(driver_state)

    def update_from_openf1_positions(
        self,
        positions: List[Dict],
        drivers_info: Dict[int, Dict],
        intervals: Optional[List[Dict]] = None,
        laps: Optional[Dict[int, List[Dict]]] = None,
        stints: Optional[Dict[int, Dict]] = None,
        pit_stops: Optional[Dict[int, int]] = None,
        *,
        now: datetime,
    ) -> None:
        """
        Join one poll's OpenF1 rows into a new state per driver in `positions`.

        Args:
            positions: Latest /position row per driver.
            drivers_info: /drivers row per driver number.
            intervals: Latest /intervals row per driver. /position carries no
                gaps, so without these no battle is detectable.
            laps: Completed laps per driver, oldest first (/laps).
            stints: Current stint row per driver (/stints), replay only.
            pit_stops: Pit stops so far per driver (/pit), replay only.
            now: Time in the data's own frame: wall time when live, race time
                under replay. Required, because a wall clock default would
                rate every historical row 'low' and cut every replayed score.
        """
        interval_rows = {row.get("driver_number"): row for row in intervals or []}
        laps = laps or {}
        stints = stints or {}
        pit_stops = pit_stops or {}

        for row in positions:
            number = row.get("driver_number")
            if not number:
                continue

            info = drivers_info.get(number, {})
            updated_at = parse_openf1_timestamp(row.get("date")) or now
            gap_to_ahead, gap_to_leader, gap_updated_at = self._resolve_gaps(
                number, interval_rows.get(number)
            )
            driver_laps = laps.get(number) or []
            compound, tyre_age = _tyre(stints.get(number), driver_laps)

            self.update_driver_state(DriverState(
                driver_number=number,
                full_name=info.get("full_name") or info.get("name_acronym", f"Driver {number}"),
                team_name=info.get("team_name", "Unknown"),
                name_acronym=info.get("name_acronym"),
                team_colour=info.get("team_colour"),
                position=row.get("position", 20),
                last_lap_time_s=driver_laps[-1].get("lap_duration") if driver_laps else None,
                gap_to_leader_s=gap_to_leader,
                gap_to_ahead_s=gap_to_ahead,
                tire_compound=compound,
                tire_age_laps=tyre_age,
                pit_stops_count=pit_stops.get(number, 0),
                updated_at=updated_at,
                gap_updated_at=gap_updated_at,
                data_confidence=_confidence(updated_at, gap_updated_at, now),
            ))

    def _resolve_gaps(
        self, driver_number: int, interval_row: Optional[Dict]
    ) -> Tuple[Optional[float], Optional[float], Optional[datetime]]:
        """
        (gap_to_ahead, gap_to_leader, gap_updated_at) for one driver.

        /intervals lags /position, so a poll may bring no row for a driver. The
        previous gap then carries forward with its original timestamp, which
        stops the closing rate from mistaking the repeat for a fresh sample.
        """
        if interval_row is not None:
            return (
                parse_gap(interval_row.get("interval")),
                parse_gap(interval_row.get("gap_to_leader")),
                parse_openf1_timestamp(interval_row.get("date")),
            )

        previous = self.current_state.get(driver_number)
        if previous is None:
            return None, None, None
        return previous.gap_to_ahead_s, previous.gap_to_leader_s, previous.gap_updated_at

    def drop_driver(self, driver_number: int) -> None:
        """Forget one driver entirely: a retirement, not a missed poll."""
        self.current_state.pop(driver_number, None)
        self.history.pop(driver_number, None)

    def clear(self) -> None:
        """Forget every driver, between sessions."""
        self.current_state.clear()
        self.history.clear()
        logger.info("State cleared")
