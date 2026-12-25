"""
Tests for the post-race analyzer.

Its log must be the detector's own view of the race with nothing filtered out:
the same battles at every tick, plus the pairs that were close but too tame to
show. Runs on the real eight-lap excerpt.
"""
from datetime import timedelta
from functools import lru_cache
import shutil

from app import analyze as analyzer
from app.analyze import LOG_FILENAME, analyze, format_summary, save_log
from app.clock import ReplayClock
from app.config import config
from app.pipeline import RacePipeline
from app.replay.engine import RaceReplay
from app.replay.store import read_rows
from tests.replay_fixtures import (
    EXCERPT_ROOT,
    EXCERPT_SESSION,
    excerpt_replay,
    excerpt_with_safety_car,
)


@lru_cache(maxsize=1)
def excerpt_log():
    """The excerpt's log, built once: it is immutable, so tests can share it."""
    return analyze(excerpt_replay())


class AdmitEverything:
    """A stability filter that hides nothing."""

    def __len__(self):
        return 0

    def admit(self, battle, gap_sample, now):
        return True

    def evict(self, now):
        pass

    def clear(self):
        pass


# --------------------------------------------------------------------------
# What is logged
# --------------------------------------------------------------------------

def test_every_tick_of_the_race_is_logged():
    replay, log = excerpt_replay(), excerpt_log()

    assert len(log.ticks) == replay.tick_count
    assert [tick.at for tick in log.ticks] == [
        replay.tick_time(index) for index in range(replay.tick_count)
    ]


def test_logged_battles_are_the_detectors_before_its_stability_filter():
    replay = excerpt_replay()
    pipeline = RacePipeline(ReplayClock(replay.start))
    pipeline.detector._stability = AdmitEverything()

    total = 0
    for (moment, tick), record in zip(replay.ticks(), excerpt_log().ticks):
        pipeline.clock.set(moment)
        pipeline.ingest(tick)
        detected = {
            (b.chaser_driver_number, b.ahead_driver_number): (b.intensity, b.battle_score)
            for b in pipeline.detect()
        }
        logged = {
            (p.chaser, p.ahead): (p.intensity, p.score)
            for p in record.pairs if p.intensity != "NONE"
        }
        assert logged == detected, f"at {moment}"
        total += len(detected)

    assert total > 0, "the excerpt has battles, or this proves nothing"


def test_close_pairs_below_watch_are_logged_too():
    pairs = [pair for tick in excerpt_log().ticks for pair in tick.pairs]

    assert any(pair.intensity == "NONE" for pair in pairs)
    assert all(0 < pair.gap_s <= config.BATTLE_MAX_GAP_S for pair in pairs)


def test_each_pair_is_adjacent_in_the_logged_order():
    for tick in excerpt_log().ticks:
        neighbours = set(zip(tick.order[1:], tick.order))
        assert {(pair.chaser, pair.ahead) for pair in tick.pairs} <= neighbours


def test_retired_cars_leave_the_order():
    for tick in excerpt_log().ticks:
        assert not set(tick.retired) & set(tick.order)


def test_a_penalised_reading_keeps_its_raw_score():
    pairs = [pair for tick in excerpt_log().ticks for pair in tick.pairs]
    penalised = [p for p in pairs if p.low_quality and p.raw_score > 0]

    assert penalised
    assert all(pair.score < pair.raw_score for pair in penalised)


def test_safety_car_ticks_are_marked_and_hold_no_battles(tmp_path):
    start = excerpt_replay().start
    deployed, ended = start + timedelta(minutes=4), start + timedelta(minutes=7)
    log = analyze(excerpt_with_safety_car(tmp_path, deployed, ended))

    # The log keeps going under the safety car, so a paused fight can resume.
    pairs = [p for t in log.ticks if t.track_status == "sc" for p in t.pairs]
    assert pairs
    assert all(pair.neutralised and pair.intensity == "NONE" for pair in pairs)


# --------------------------------------------------------------------------
# Repeatability and output
# --------------------------------------------------------------------------

def test_analyzing_twice_gives_the_same_log_and_the_same_file(tmp_path):
    first = excerpt_log()
    second = analyze(RaceReplay(excerpt_replay().archive))
    assert first == second

    saved = [save_log(log, tmp_path / name) for log, name in ((first, "a"), (second, "b"))]
    assert saved[0].read_bytes() == saved[1].read_bytes()


def test_a_saved_log_reads_back_with_one_row_per_tick(tmp_path):
    log = excerpt_log()
    rows = read_rows(save_log(log, tmp_path))

    assert len(rows) == len(log.ticks)
    assert [len(row["pairs"]) for row in rows] == [len(tick.pairs) for tick in log.ticks]
    assert rows[-1]["order"] == list(log.ticks[-1].order)


def test_summary_names_the_race_and_counts_ticks():
    summary = format_summary(excerpt_log())

    assert "Hungarian Grand Prix" in summary
    assert f"{len(excerpt_log().ticks):,} ticks" in summary


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------

def test_command_writes_a_file_only_when_asked(tmp_path, capsys):
    sessions = tmp_path / "sessions"
    shutil.copytree(EXCERPT_ROOT, sessions)
    command = ["--session-key", str(EXCERPT_SESSION), "--data-dir", str(sessions)]
    saved = tmp_path / "derived" / str(EXCERPT_SESSION) / LOG_FILENAME

    assert analyzer.main(command) == 0
    assert not saved.exists()

    assert analyzer.main(command + ["--save"]) == 0
    assert saved.exists()
    assert str(saved) in capsys.readouterr().out


def test_an_uncached_race_is_an_error_not_a_traceback(tmp_path, capsys):
    assert analyzer.main(["--session-key", "1", "--data-dir", str(tmp_path)]) == 1
    assert "app.ingest" in capsys.readouterr().err
