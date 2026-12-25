"""
Replay one cached race at full speed and log every close pair at every tick.

    python -m app.analyze --session-key 9928
    python -m app.analyze --session-key 9928 --save

The dashboard only needs the battles worth showing right now. A post-race
report needs the whole story: how a fight built up, the ticks where it dipped
below WATCH, and who was ahead when it ended. So this log keeps every pair
within BATTLE_MAX_GAP_S, plus the full running order. The order is what reveals
a pass, or a third car splitting a pair, once the two are out of range.

A race takes seconds to analyze, so the log normally stays in memory. `--save`
writes a copy to data/derived/ for inspection; it is not committed.
"""
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import argparse
import logging
import sys

from app.battle import PairReading
from app.clock import ReplayClock
from app.pipeline import RacePipeline
from app.replay.engine import RaceReplay
from app.replay.store import SessionStore, write_rows
from app.scoring import gap_sample_time

LOG_FILENAME = "battle_log.json.gz"


# --------------------------------------------------------------------------
# The log
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class PairRecord:
    """Two neighbouring cars within range of each other at one tick."""
    chaser: int                     # driver numbers
    ahead: int
    ahead_position: int
    gap_s: float
    # When the gap was measured. It refreshes about every 4s, so several ticks
    # in a row can carry the same reading.
    gap_at: datetime
    closing_rate: Optional[float]   # s/s, negative = closing
    pace_delta: Optional[float]     # s/lap, negative = chaser is faster
    # The score before and after the condition penalties. Both are kept so the
    # penalties themselves can be judged against how battles really ended.
    raw_score: float
    score: float
    intensity: str                  # HOT | WATCH | NONE
    pit_window: bool
    neutralised: bool
    low_quality: bool
    chaser_compound: Optional[str]
    chaser_tyre_age: Optional[int]
    ahead_compound: Optional[str]
    ahead_tyre_age: Optional[int]

    @classmethod
    def from_reading(cls, reading: PairReading) -> "PairRecord":
        chaser, ahead = reading.chaser, reading.ahead
        return cls(
            chaser=chaser.driver_number,
            ahead=ahead.driver_number,
            ahead_position=ahead.position,
            gap_s=reading.gap_s,
            gap_at=gap_sample_time(chaser),
            closing_rate=reading.closing_rate,
            pace_delta=reading.pace_delta,
            raw_score=reading.breakdown.raw,
            score=reading.breakdown.score,
            intensity=reading.intensity,
            pit_window=reading.flags.pit_window_active,
            neutralised=reading.flags.under_yellow,
            low_quality=reading.flags.data_quality_warning,
            chaser_compound=chaser.tire_compound,
            chaser_tyre_age=chaser.tire_age_laps,
            ahead_compound=ahead.tire_compound,
            ahead_tyre_age=ahead.tire_age_laps,
        )


@dataclass(frozen=True)
class TickRecord:
    """The race at one instant."""
    at: datetime
    lap: int                        # the leader's lap, as the replay header shows
    track_status: Optional[str]
    order: Tuple[int, ...]          # driver numbers, leader first, retired cars left out
    retired: Tuple[int, ...]        # everyone out of the race so far
    pit_stops: Dict[int, int]       # stops so far; drivers yet to stop are absent
    pairs: Tuple[PairRecord, ...]   # from the front back


@dataclass(frozen=True)
class BattleLog:
    """Every tick of one race."""
    session_key: int
    year: Optional[int]
    meeting_name: Optional[str]
    total_laps: Optional[int]
    tick_s: float
    ticks: Tuple[TickRecord, ...]


def analyze(replay: RaceReplay) -> BattleLog:
    """Run a whole race through a fresh pipeline, recording each tick."""
    pipeline = RacePipeline(ReplayClock(replay.start), name=f"analyze-{replay.session_key}")

    ticks = []
    for moment, tick in replay.ticks():
        pipeline.clock.set(moment)
        pipeline.ingest(tick)
        running = sorted(pipeline.current_states(), key=lambda state: state.position)
        ticks.append(TickRecord(
            at=moment,
            lap=replay.lap_at(moment),
            track_status=tick.track_status,
            order=tuple(state.driver_number for state in running),
            retired=tuple(sorted(tick.retired)),
            pit_stops=dict(tick.pit_stops),
            pairs=tuple(PairRecord.from_reading(r) for r in pipeline.pair_readings()),
        ))

    manifest = replay.archive.manifest
    return BattleLog(
        session_key=replay.session_key,
        year=manifest.year,
        meeting_name=manifest.meeting_name,
        total_laps=replay.total_laps,
        tick_s=replay.tick_s,
        ticks=tuple(ticks),
    )


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def save_log(log: BattleLog, root: Path) -> Path:
    """Write the log's ticks to `root/{session_key}/`, and return the path."""
    path = root / str(log.session_key) / LOG_FILENAME
    write_rows(path, [asdict(tick) for tick in log.ticks])
    return path


def format_summary(log: BattleLog) -> str:
    """A few lines to check a run by eye."""
    pairs = [pair for tick in log.ticks for pair in tick.pairs]
    # Unordered, so that a pair counts once however often the lead changes.
    matchups = {frozenset((pair.chaser, pair.ahead)) for pair in pairs}

    def minutes(readings: int) -> str:
        return f"{readings * log.tick_s / 60:.1f} min"

    watch = sum(pair.intensity == "WATCH" for pair in pairs)
    hot = sum(pair.intensity == "HOT" for pair in pairs)
    low_quality = sum(pair.low_quality for pair in pairs)
    low_quality_share = low_quality / len(pairs) if pairs else 0

    return "\n".join([
        f"{log.year or '?'} {log.meeting_name or 'Unknown race'} (session {log.session_key})",
        f"  race         {log.total_laps or '?'} laps, "
        f"{len(log.ticks):,} ticks, {minutes(len(log.ticks))}",
        f"  close pairs  {len(matchups)} pairs of drivers, {len(pairs):,} readings",
        f"  WATCH        {minutes(watch)} (added up over all pairs)",
        f"  HOT          {minutes(hot)}",
        f"  low quality  {low_quality_share:.0%} of readings",
    ])


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.analyze",
        description="Log every close pair of a cached race, tick by tick.",
    )
    parser.add_argument("--session-key", type=int, required=True, help="a race cached by app.ingest")
    parser.add_argument("--data-dir", type=Path, default=None, help="where the cached races are")
    parser.add_argument(
        "--save", action="store_true",
        help=f"also write derived/<session key>/{LOG_FILENAME} beside the cached races",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(message)s")

    store = SessionStore(args.data_dir)
    try:
        archive = store.load(args.session_key)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    log = analyze(RaceReplay(archive))
    print(format_summary(log))
    if args.save:
        print(f"Wrote {save_log(log, store.root.parent / 'derived')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
