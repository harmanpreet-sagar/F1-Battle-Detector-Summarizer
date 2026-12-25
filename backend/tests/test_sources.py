"""
Tests for LiveSource, driven by a stub client so nothing touches the network.

ReplaySource is tested with the replay engine, in test_replay.py.
"""
from datetime import datetime, timezone
import asyncio

from app.clock import ReplayClock, WallClock
from app.models import SessionStatus
from app.pipeline import RacePipeline
from app.sources import DataSource, LiveSource
from tests.fakes import StubHealth, first_ticks

RACE_TIME = datetime(2025, 9, 7, 13, 5, 0, tzinfo=timezone.utc)


class StubSessions:
    """Stands in for SessionManager."""

    def __init__(self, session=None):
        self._session = session

    def get_current_session(self):
        return self._session

    def is_session_active(self):
        return self._session is not None


def a_session(track_status="green"):
    return SessionStatus(
        session_key=9999, session_name="Race", session_type="Race",
        session_status="started", circuit_short_name="Monza",
        meeting_name="Italian Grand Prix", track_status=track_status,
        gmt_offset="+00:00", updated_at=RACE_TIME,
    )


class StubClient:
    """Returns one fixed poll of OpenF1 rows, and counts calls."""

    def __init__(self):
        self.calls = 0

    async def get_latest_positions(self, session_key):
        self.calls += 1
        stamp = RACE_TIME.isoformat()
        return [
            {"driver_number": 1, "position": 1, "date": stamp},
            {"driver_number": 44, "position": 2, "date": stamp},
        ]

    async def get_latest_intervals(self, session_key):
        stamp = RACE_TIME.isoformat()
        return [
            {"driver_number": 1, "interval": None, "gap_to_leader": 0, "date": stamp},
            {"driver_number": 44, "interval": 0.4, "gap_to_leader": 0.4, "date": stamp},
        ]

    async def get_drivers(self, session_key):
        return [
            {"driver_number": 1, "full_name": "M. Verstappen", "team_name": "Red Bull Racing"},
            {"driver_number": 44, "full_name": "L. Hamilton", "team_name": "Ferrari"},
        ]

    async def get_latest_laps(self, session_key, count):
        return {1: [{"lap_duration": 90.5}], 44: [{"lap_duration": 90.0}]}


def test_live_source_satisfies_the_protocol():
    assert isinstance(LiveSource(WallClock(), StubSessions()), DataSource)


def test_live_source_yields_raw_rows_from_the_client():
    client, health = StubClient(), StubHealth()
    source = LiveSource(
        ReplayClock(RACE_TIME), StubSessions(a_session("green")),
        client=client, health=health,
    )

    tick, = asyncio.run(first_ticks(source, 1))

    assert [row["driver_number"] for row in tick.positions] == [1, 44]
    assert tick.drivers_info[44]["team_name"] == "Ferrari"
    assert tick.laps[44] == [{"lap_duration": 90.0}]
    assert tick.track_status == "green"
    assert health.positions == 1
    assert health.laps == 1


def test_live_source_ticks_feed_the_pipeline():
    """End to end through the runner loop's two lines, without the network."""
    clock = ReplayClock(RACE_TIME)
    pipeline = RacePipeline(clock=clock, name="live")
    source = LiveSource(
        clock, StubSessions(a_session("green")),
        client=StubClient(), health=StubHealth(),
    )

    for tick in asyncio.run(first_ticks(source, 1)):
        pipeline.ingest(tick)
        pipeline.detect()

    chaser = pipeline.state.get_current_state(44)
    assert chaser.gap_to_ahead_s == 0.4
    # Scored at race time, so a 2025 row is fresh rather than a year stale
    assert chaser.data_confidence == "high"


def test_live_source_waits_when_no_session_is_active():
    """
    With no session there is nothing to poll, and crucially no request is made.
    """
    client = StubClient()
    source = LiveSource(
        ReplayClock(RACE_TIME), StubSessions(None), client=client, health=StubHealth()
    )

    async def take_nothing():
        ticks = source.ticks()
        try:
            await asyncio.wait_for(ticks.__anext__(), timeout=0.25)
        except asyncio.TimeoutError:
            return "waited"
        finally:
            await ticks.aclose()
        return "yielded"

    assert asyncio.run(take_nothing()) == "waited"
    assert client.calls == 0
