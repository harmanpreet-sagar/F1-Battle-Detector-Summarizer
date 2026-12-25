"""
The arithmetic behind a battle: trends, score and rank.

Pure functions of driver history. What persists between polls lives in
app.stability; app.battle puts the two together.
"""
from datetime import datetime
from typing import List, Optional

from app.config import config
from app.models import BattleFlags, DriverState, ScoreBreakdown

# Weights of the three terms in the battle score. They sum to 1.
GAP_WEIGHT = 0.5
CLOSING_WEIGHT = 0.3
PACE_WEIGHT = 0.2

# A gap that jumps by more than this between polls suggests a pit stop.
PIT_GAP_JUMP_S = 10.0

# Race points for P1..P10. Unchanged since 2010; the fastest-lap point of
# 2019-2024 needed a top-ten finish and a specific lap, so it is left out.
RACE_POINTS = (25, 18, 15, 12, 10, 8, 6, 4, 2, 1)


# -- trends -------------------------------------------------------------

def gap_sample_time(state: DriverState) -> datetime:
    """
    When the gap on this state was actually measured.

    Gaps come from /intervals, which refreshes slower than the position poll, so
    the interval timestamp - not the poll timestamp - is the real sample time.
    """
    return state.gap_updated_at or state.updated_at


def calculate_closing_rate(history: List[DriverState]) -> Optional[float]:
    """Change in gap over the trend window, in s/s. Negative = closing."""
    # One point per distinct gap measurement. The same /intervals row is served
    # across several polls; counting the repeats would read as a stalled gap.
    samples = []
    for state in history[-config.BATTLE_GAP_TREND_WINDOW:]:
        if state.gap_to_ahead_s is None:
            continue
        sample_time = gap_sample_time(state)
        if samples and samples[-1][0] == sample_time:
            continue
        samples.append((sample_time, state.gap_to_ahead_s))

    if len(samples) < 2:
        return None

    first_time, first_gap = samples[0]
    last_time, last_gap = samples[-1]

    # Real timestamps, not the configured poll interval: retries and slow
    # responses make polling drift.
    time_span = (last_time - first_time).total_seconds()
    if time_span <= 0:
        return None

    return (last_gap - first_gap) / time_span


def _recent_lap_times(history: List[DriverState]) -> List[float]:
    """The last few lap times, skipping the repeats between completed laps."""
    times = []
    for state in history:
        lap_time = state.last_lap_time_s
        if lap_time is not None and (not times or times[-1] != lap_time):
            times.append(lap_time)
    return times[-config.BATTLE_PACE_TREND_WINDOW:]


def calculate_pace_delta(
    chaser_history: List[DriverState],
    ahead_history: List[DriverState],
) -> Optional[float]:
    """Difference in mean recent lap time, in s/lap. Negative = chaser is faster."""
    chaser_times = _recent_lap_times(chaser_history)
    ahead_times = _recent_lap_times(ahead_history)

    if not chaser_times or not ahead_times:
        return None

    return (sum(chaser_times) / len(chaser_times)) - (sum(ahead_times) / len(ahead_times))


def detect_pit_window(history: List[DriverState]) -> bool:
    """Whether the driver likely just pitted, judged by a sudden jump in gap."""
    if len(history) < 2:
        return False

    previous, latest = history[-2].gap_to_ahead_s, history[-1].gap_to_ahead_s
    if not previous or not latest:
        return False
    return abs(latest - previous) > PIT_GAP_JUMP_S


# -- score --------------------------------------------------------------

def score_breakdown(
    gap_s: float,
    closing_rate: Optional[float],
    pace_delta: Optional[float],
    flags: BattleFlags,
) -> ScoreBreakdown:
    """The battle score (0-1, higher is closer fought) and what each term adds."""
    # Each term runs 0-1. A negative rate or delta favours the chaser.
    gap_score = max(0, 1 - (gap_s / config.BATTLE_MAX_GAP_S))

    closing_score = 0.0
    if closing_rate is not None and closing_rate < 0:
        closing_score = min(1.0, abs(closing_rate) * 10)

    pace_score = 0.0
    if pace_delta is not None and pace_delta < 0:
        pace_score = min(1.0, abs(pace_delta) * 2)

    gap_part = gap_score * GAP_WEIGHT
    closing_part = closing_score * CLOSING_WEIGHT
    pace_part = pace_score * PACE_WEIGHT
    raw_score = gap_part + closing_part + pace_part

    multiplier = 1.0
    if flags.under_yellow:
        multiplier *= 0.5
    if flags.pit_window_active:
        multiplier *= 0.3
    if flags.data_quality_warning:
        multiplier *= 0.7

    return ScoreBreakdown(
        gap=gap_part,
        closing=closing_part,
        pace=pace_part,
        raw=raw_score,
        multiplier=multiplier,
        score=raw_score * multiplier,
    )


# -- rank ---------------------------------------------------------------

def _points_for(position: int) -> int:
    return RACE_POINTS[position - 1] if 1 <= position <= len(RACE_POINTS) else 0


def points_at_stake(ahead_position: int) -> int:
    """
    Points that change hands if the chaser passes: the lead is worth 7, P10
    against P11 still 1, and nothing below the points matters to the table.
    """
    return _points_for(ahead_position) - _points_for(ahead_position + 1)


# The most any one pass is worth (the lead), which the boost is scaled by.
MAX_POINTS_AT_STAKE = max(points_at_stake(p) for p in range(1, len(RACE_POINTS) + 1))


def rank_score(battle_score: float, ahead_position: int) -> float:
    """
    Where a battle goes in the list: its score, boosted by what it is for.

    The boost runs from x1 (no points at stake) to x2 (the lead), so two equal
    fights are ordered by position, but a hot fight at the back can still
    outrank a dull one in the points. HOT/WATCH ignore this boost.
    """
    return battle_score * (1 + points_at_stake(ahead_position) / MAX_POINTS_AT_STAKE)
