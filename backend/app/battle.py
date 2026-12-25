"""
Battle detection: which adjacent cars are fighting, and how hard.

The numbers come from app.scoring; app.stability decides when a battle has
lasted long enough to show.
"""
from datetime import datetime
from typing import Dict, List, Optional

from app.config import config
from app.models import Battle, BattleFlags, DriverState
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


def _assess(
    chaser: DriverState,
    ahead: DriverState,
    chaser_history: List[DriverState],
    ahead_history: List[DriverState],
    track_status: Optional[str],
    season: Optional[int],
) -> Optional[Battle]:
    """The battle between two neighbouring cars, or None if there isn't one."""
    if not _in_range(chaser, ahead):
        return None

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
    intensity = _classify(breakdown.score, gap, is_closing)
    if intensity == "NONE":
        return None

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
        gap_now_s=gap,
        closing_rate_s_per_s=closing_rate,
        pace_delta_s_per_lap=pace_delta,
        battle_score=breakdown.score,
        score_breakdown=breakdown,
        points_at_stake=points_at_stake(ahead.position),
        rank_score=rank_score(breakdown.score, ahead.position),
        intensity=intensity,
        explanation=_explain(gap, closing_rate, pace_delta, flags, season),
        trend_gap_s=[state.gap_to_ahead_s for state in trend],
        # Position-row times, not gap sample times, so these often repeat.
        trend_timestamps=[state.updated_at for state in trend],
        flags=flags,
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
        running_order = sorted(driver_states, key=lambda state: state.position)

        battles = []
        for ahead, chaser in zip(running_order, running_order[1:]):
            battle = _assess(
                chaser,
                ahead,
                driver_histories.get(chaser.driver_number, []),
                driver_histories.get(ahead.driver_number, []),
                track_status,
                season,
            )
            if battle and self._stability.admit(battle, gap_sample_time(chaser), now):
                battles.append(battle)

        self._stability.evict(now)
        battles.sort(key=lambda battle: battle.rank_score, reverse=True)

        self._latest = battles
        self._detected_at = now
        return list(battles)
