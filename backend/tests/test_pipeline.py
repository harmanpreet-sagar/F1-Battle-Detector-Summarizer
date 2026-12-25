"""
Tests for RacePipeline: rows in, battles out, and no state shared between two
pipelines in the same process.
"""
from datetime import datetime, timedelta, timezone

from app.clock import ReplayClock
from app.config import config
from app.pipeline import RacePipeline, TickData

RACE_TIME = datetime(2025, 9, 7, 13, 5, 0, tzinfo=timezone.utc)

DRIVERS_INFO = {
    1: {"full_name": "M. Verstappen", "team_name": "Red Bull Racing"},
    44: {"full_name": "L. Hamilton", "team_name": "Ferrari"},
}


def rows_tick(at: datetime, gap, track_status=None, gap_at=None) -> TickData:
    """
    A leader and a chaser `gap` behind, as raw OpenF1 rows.

    `gap_at` is when the gap was measured, if that was before `at`.
    """
    stamp = at.isoformat()
    gap_stamp = (gap_at or at).isoformat()
    return TickData(
        positions=[
            {"driver_number": 1, "position": 1, "date": stamp},
            {"driver_number": 44, "position": 2, "date": stamp},
        ],
        intervals=[
            {"driver_number": 1, "interval": None, "gap_to_leader": 0, "date": gap_stamp},
            {"driver_number": 44, "interval": gap, "gap_to_leader": gap, "date": gap_stamp},
        ],
        drivers_info=DRIVERS_INFO,
        laps={1: [{"lap_duration": 90.5}], 44: [{"lap_duration": 90.0}]},
        track_status=track_status,
    )


def mature(pipeline, clock, track_status=None):
    """Feed enough distinct gap readings for a battle to clear the filter."""
    battles = []
    for i in range(config.BATTLE_MIN_DURATION_UPDATES):
        at = RACE_TIME + timedelta(seconds=4.0 * i)
        clock.set(at)
        pipeline.ingest(rows_tick(at, 0.35 - 0.01 * i, track_status))
        battles = pipeline.detect()
    return battles


def new_pipeline(name="test"):
    clock = ReplayClock(RACE_TIME)
    return RacePipeline(clock=clock, name=name), clock


# --------------------------------------------------------------------------
# Ingest
# --------------------------------------------------------------------------

def test_ingest_accepts_raw_openf1_rows():
    """Positions joined to intervals, scored at the tick's time."""
    pipeline, clock = new_pipeline()
    pipeline.ingest(rows_tick(RACE_TIME, 0.4))

    chaser = pipeline.state.get_current_state(44)
    assert chaser.gap_to_ahead_s == 0.4
    assert chaser.full_name == "L. Hamilton"
    # Judged against race time, so a 2025 row is fresh rather than a year stale
    assert chaser.data_confidence == "high"


def test_ingest_of_an_empty_tick_leaves_state_alone():
    pipeline, clock = new_pipeline()
    pipeline.ingest(rows_tick(RACE_TIME, 0.4))
    pipeline.ingest(TickData())

    assert len(pipeline.current_states()) == 2


def test_detect_with_no_state_returns_empty():
    pipeline, clock = new_pipeline()

    assert pipeline.detect() == []
    assert pipeline.detected_at is None


def test_no_battles_outlive_the_last_driver():
    pipeline, clock = new_pipeline()
    assert mature(pipeline, clock)

    clock.set(RACE_TIME + timedelta(minutes=1))
    pipeline.ingest(TickData(retired=[1, 44]))

    assert pipeline.detect() == []
    assert pipeline.latest_battles() == []
    # Not None, which the API reports as still waiting for data.
    assert pipeline.detected_at == clock.now()


# --------------------------------------------------------------------------
# Detection from rows
# --------------------------------------------------------------------------

def test_raw_rows_become_a_battle():
    pipeline, clock = new_pipeline()

    battles = mature(pipeline, clock)

    assert [b.battle_id for b in battles] == ["44_1"]
    assert battles[0].gap_now_s == 0.35 - 0.01 * (config.BATTLE_MIN_DURATION_UPDATES - 1)
    assert battles[0].pace_delta_s_per_lap == -0.5
    assert battles[0].intensity == "WATCH"


def test_a_repeated_interval_row_does_not_mature_a_battle():
    """
    A real /intervals row repeats across polls until the endpoint refreshes, so
    a battle must count its readings, not the polls that carried them.
    """
    pipeline, clock = new_pipeline()

    polls = config.BATTLE_MIN_DURATION_UPDATES + 1
    for i in range(polls):
        at = RACE_TIME + timedelta(seconds=1.5 * i)
        clock.set(at)
        pipeline.ingest(rows_tick(at, 0.35, gap_at=RACE_TIME))
        assert pipeline.detect() == []

    # Every poll was kept, and the one battle is held back rather than missed
    assert len(pipeline.state.get_history(44)) == polls
    assert {state.gap_updated_at for state in pipeline.state.get_history(44)} == {RACE_TIME}
    assert pipeline.detector.tracked_count == 1


# --------------------------------------------------------------------------
# Isolation - the reason the pipeline exists
# --------------------------------------------------------------------------

def test_two_pipelines_do_not_share_state():
    live, live_clock = new_pipeline("live")
    replay, replay_clock = new_pipeline("replay")

    mature(live, live_clock)

    assert len(live.latest_battles()) == 1
    assert replay.latest_battles() == []
    assert replay.current_states() == []
    assert replay.detected_at is None


def test_two_pipelines_keep_independent_clocks():
    live, live_clock = new_pipeline("live")
    replay, replay_clock = new_pipeline("replay")

    replay_clock.advance(timedelta(hours=3))

    live.ingest(rows_tick(RACE_TIME, 0.4))
    live.detect()
    replay.ingest(rows_tick(RACE_TIME, 0.4))
    replay.detect()

    assert live.detected_at == RACE_TIME
    assert replay.detected_at == RACE_TIME + timedelta(hours=3)


def test_resetting_one_pipeline_leaves_the_other_alone():
    live, live_clock = new_pipeline("live")
    replay, replay_clock = new_pipeline("replay")

    mature(live, live_clock)
    mature(replay, replay_clock)
    replay.reset()

    assert len(live.latest_battles()) == 1
    assert replay.latest_battles() == []
    assert replay.current_states() == []
    assert replay.track_status is None


# --------------------------------------------------------------------------
# Track status
# --------------------------------------------------------------------------

def test_track_status_from_the_tick_reaches_detection():
    """A safety car halves the score, which drops this battle out of contention."""
    pipeline, clock = new_pipeline()

    assert mature(pipeline, clock, track_status="sc") == []
    assert pipeline.track_status == "sc"
