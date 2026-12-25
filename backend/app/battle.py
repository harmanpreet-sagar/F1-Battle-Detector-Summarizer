"""
Battle detection: which adjacent cars are fighting, and how hard.

It happens in two steps. `measure_pairs` takes a reading of every close pair,
good fight or not; `BattleDetector` keeps the readings worth showing. The post-race
analyzer (app.analyze) uses the first step alone, because a battle's story
includes the ticks where it fell below the threshold.

The numbers come from app.scoring; app.stability decides when a battle has
lasted long enough to show.
"""
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, List, Optional

from app.config import config
from app.models import Battle, BattleFlags, DriverState, ScoreBreakdown
from app.scoring import (
    calculate_closing_rate,
    calculate_pace_delta,
    detect_pit_window,
    gap_sample_time,
    points_at_stake,
    rank_score,
    score_breakdown,
)
from app.stability import StabilityFilter

# Track statuses under which nobody may race. A red flag belongs here too:
# whatever gaps are left over from before it are not a battle.
NOT_RACING = ("yellow", "sc", "vsc", "red")


@dataclass(frozen=True)
class PairReading:
    """
    One tick's measurement of two neighbouring cars within BATTLE_MAX_GAP_S.

    `intensity` is "NONE" for a pair that is close but not a battle.
    """
    chaser: DriverState
    ahead: DriverState
    gap_s: float
    closing_rate: Optional[float]   # s/s, negative = closing
    pace_delta: Optional[float]     # s/lap, negative = chaser is faster
    flags: BattleFlags
    breakdown: ScoreBreakdown
    intensity: str                  # HOT | WATCH | NONE


def within_one_second(season: Optional[int]) -> str:
    """What a sub-second gap buys the chaser under that year's rules."""
    if season is not None and season < 2026:
        return "Within DRS range"
    return "Within 1s (Overtake Mode range)"


def _in_range(chaser: DriverState, ahead: DriverState) -> bool:
    """Whether two neighbours in the running order are close enough to assess."""
    gap = chaser.gap_to_ahead_s
    # Rows arriving at different times can briefly give two cars one position.
    return (
        ahead.position < chaser.position
        and gap is not None
        and 0 < gap <= config.BATTLE_MAX_GAP_S
    )


def _classify(score: float, gap: float, is_closing: bool) -> str:
    if score > config.BATTLE_HOT_SCORE and gap < config.BATTLE_HOT_GAP_S and is_closing:
        return "HOT"
    if score > config.BATTLE_WATCH_SCORE and gap < config.BATTLE_WATCH_GAP_S:
        return "WATCH"
    return "NONE"


def _explain(
    gap: float,
    closing_rate: Optional[float],
    pace_delta: Optional[float],
    flags: BattleFlags,
    season: Optional[int],
) -> str:
    """The one-line reason shown under a battle."""
    parts = []
    if closing_rate is not None and closing_rate < 0:
        # Real rates are hundredths of a second per second; per minute is legible.
        parts.append(f"Closing {abs(closing_rate) * 60:.2f}s/min")
    if pace_delta is not None and pace_delta < 0:
        parts.append(f"{abs(pace_delta):.2f}s/lap quicker")
    if gap < 1.0:
        parts.append(within_one_second(season))
    if flags.pit_window_active:
        parts.append("Pit window active")
    return " • ".join(parts) or f"Gap: {gap:.3f}s"


def _measure_pair(
    chaser: DriverState,
    ahead: DriverState,
    chaser_history: List[DriverState],
    ahead_history: List[DriverState],
    track_status: Optional[str],
) -> PairReading:
    """Trends, score and intensity for two cars already known to be in range."""
    gap = chaser.gap_to_ahead_s
    closing_rate = calculate_closing_rate(chaser_history)
    pace_delta = calculate_pace_delta(chaser_history, ahead_history)
    flags = BattleFlags(
        pit_window_active=detect_pit_window(chaser_history),
        under_yellow=track_status in NOT_RACING,
        data_quality_warning=(
            chaser.data_confidence != "high" or ahead.data_confidence != "high"
        ),
    )
    breakdown = score_breakdown(gap, closing_rate, pace_delta, flags)
    is_closing = closing_rate is not None and closing_rate < 0

    return PairReading(
        chaser=chaser,
        ahead=ahead,
        gap_s=gap,
        closing_rate=closing_rate,
        pace_delta=pace_delta,
        flags=flags,
        breakdown=breakdown,
        intensity=_classify(breakdown.score, gap, is_closing),
    )


def measure_pairs(
    driver_states: List[DriverState],
    driver_histories: Dict[int, List[DriverState]],
    track_status: Optional[str] = None,
) -> List[PairReading]:
    """A reading for every pair of neighbours in range, from the front back."""
    running_order = sorted(driver_states, key=lambda state: state.position)
    return [
        _measure_pair(
            chaser,
            ahead,
            driver_histories.get(chaser.driver_number, []),
            driver_histories.get(ahead.driver_number, []),
            track_status,
        )
        for ahead, chaser in zip(running_order, running_order[1:])
        if _in_range(chaser, ahead)
    ]


def _to_battle(
    reading: PairReading,
    chaser_history: List[DriverState],
    season: Optional[int],
) -> Battle:
    """A reading in the shape the API serves, with its rank and wording."""
    chaser, ahead = reading.chaser, reading.ahead
    score = reading.breakdown.score
    trend = [
        state for state in chaser_history[-config.BATTLE_GAP_TREND_WINDOW:]
        if state.gap_to_ahead_s is not None
    ]
    return Battle(
        battle_id=f"{chaser.driver_number}_{ahead.driver_number}",
        chaser_driver_number=chaser.driver_number,
        ahead_driver_number=ahead.driver_number,
        chaser_position=chaser.position,
        ahead_position=ahead.position,
        gap_now_s=reading.gap_s,
        closing_rate_s_per_s=reading.closing_rate,
        pace_delta_s_per_lap=reading.pace_delta,
        battle_score=score,
        score_breakdown=reading.breakdown,
        points_at_stake=points_at_stake(ahead.position),
        rank_score=rank_score(score, ahead.position),
        intensity=reading.intensity,
        explanation=_explain(
            reading.gap_s, reading.closing_rate, reading.pace_delta, reading.flags, season
        ),
        trend_gap_s=[state.gap_to_ahead_s for state in trend],
        # Position-row times, not gap sample times, so these often repeat.
        trend_timestamps=[state.updated_at for state in trend],
        flags=reading.flags,
    )


class BattleDetector:
    """
    Detects battles and owns the state that survives between polls.

    Run it once per data poll, not once per HTTP request: the stability filter
    and its eviction must advance with incoming data, not client traffic.
    """

    def __init__(self):
        self._stability = StabilityFilter()
        self._latest: List[Battle] = []
        self._detected_at: Optional[datetime] = None

    @property
    def latest_battles(self) -> List[Battle]:
        """Battles from the most recent poll, as a copy callers may change."""
        return list(self._latest)

    @property
    def detected_at(self) -> Optional[datetime]:
        """When detection last ran, or None if it never has."""
        return self._detected_at

    @property
    def tracked_count(self) -> int:
        """Battles being held by the stability filter, shown or not."""
        return len(self._stability)

    def reset(self) -> None:
        """Drop all tracked and cached battles."""
        self._stability.clear()
        self._latest = []
        self._detected_at = None

    def detect(
        self,
        driver_states: List[DriverState],
        driver_histories: Dict[int, List[DriverState]],
        track_status: Optional[str] = None,
        *,
        now: datetime,
        season: Optional[int] = None,
    ) -> List[Battle]:
        """
        Detect battles between adjacent cars, highest rank_score first, and
        cache the result.

        `now` is the time in the data's own frame: wall time when live, race
        time under replay. It is required because eviction is measured against
        it, and a wall clock default would silently stretch the eviction window
        at replay speed. `season` only affects the wording.
        """
        battles = []
        for reading in measure_pairs(driver_states, driver_histories, track_status):
            if reading.intensity == "NONE":
                continue
            chaser = reading.chaser
            battle = _to_battle(
                reading, driver_histories.get(chaser.driver_number, []), season
            )
            if self._stability.admit(battle, gap_sample_time(chaser), now):
                battles.append(battle)

        self._stability.evict(now)
        battles.sort(key=lambda battle: battle.rank_score, reverse=True)

        self._latest = battles
        self._detected_at = now
        return list(battles)
