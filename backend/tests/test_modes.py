"""Tests for choosing a mode at startup, and for the background jobs."""
from datetime import timedelta
import asyncio
import os
import subprocess
import sys
import time

from fastapi.testclient import TestClient
import pytest

from app import modes, session
from app.clock import ReplayClock
from app.config import DATA_MODES, resolve_data_mode, resolve_stateless
from app.health import health_manager
from app.main import create_app
from app.modes import ContinuousReplay, LiveMode, StatelessReplay, choose_mode, poll_session
from app.openf1_client import OpenF1APIError
from app.pipeline import RacePipeline
from app.replay.broadcast import Broadcast
from tests.fakes import StubHealth
from tests.replay_fixtures import excerpt_replay


# --------------------------------------------------------------------------
# DATA_MODE and DEMO_STATELESS
# --------------------------------------------------------------------------

def test_data_mode_defaults_to_replay(monkeypatch):
    """Nothing set means no network. Live needs a paid token."""
    monkeypatch.delenv("DATA_MODE", raising=False)

    assert resolve_data_mode() == "replay"


@pytest.mark.parametrize("mode", DATA_MODES)
def test_data_mode_ignores_case(monkeypatch, mode):
    monkeypatch.setenv("DATA_MODE", mode.upper())

    assert resolve_data_mode() == mode


@pytest.mark.parametrize("value", ["banana", "mock"])
def test_an_invalid_data_mode_names_the_valid_ones(monkeypatch, value):
    monkeypatch.setenv("DATA_MODE", value)

    with pytest.raises(ValueError, match=f"{value}.*replay, live"):
        resolve_data_mode()


@pytest.mark.parametrize("vercel,value,expected", [
    (None, None, False),    # Docker and local runs keep the background task
    ("1", None, True),      # Vercel sets VERCEL=1 by itself
    ("1", "true", True),
    ("1", "1", True),
    ("1", "false", False),
])
def test_stateless_follows_vercel_unless_told_otherwise(monkeypatch, vercel, value, expected):
    for name, setting in (("VERCEL", vercel), ("DEMO_STATELESS", value)):
        if setting is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, setting)

    assert resolve_stateless() is expected


@pytest.mark.parametrize("data_mode,stateless,expected", [
    ("replay", True, StatelessReplay),
    ("replay", False, ContinuousReplay),
    ("live", False, LiveMode),
])
def test_choose_mode(data_mode, stateless, expected):
    assert type(choose_mode(data_mode, stateless)) is expected


def test_live_cannot_be_stateless():
    with pytest.raises(ValueError, match="DATA_MODE=replay"):
        choose_mode("live", stateless=True)


def test_the_entry_point_is_configured_from_the_environment():
    """A fresh interpreter, because app.main reads its settings on import."""
    result = subprocess.run(
        [sys.executable, "-c",
         "from app.main import app; print(type(app.state.mode).__name__)"],
        env={**os.environ, "DATA_MODE": "replay", "DEMO_STATELESS": "true"},
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        capture_output=True, text=True,
    )

    assert result.stdout.strip() == "StatelessReplay", result.stderr


# --------------------------------------------------------------------------
# Background jobs
# --------------------------------------------------------------------------

def test_stateless_replay_starts_nothing():
    assert StatelessReplay().background_jobs() == []


def test_the_server_plays_the_race_in_the_background():
    """The container path end to end: startup, seek to now, serve, shut down."""
    replay = excerpt_replay()
    broadcast = Broadcast([replay], speed=1, epoch=replay.start)
    moment = broadcast.epoch + timedelta(seconds=200 * replay.tick_s + 0.3)
    expected = replay.tick_time(200).isoformat()

    with TestClient(create_app(ContinuousReplay(broadcast, now=lambda: moment))) as client:
        deadline = time.monotonic() + 10
        while client.get("/api/battles/top").json()["detected_at"] != expected:
            assert time.monotonic() < deadline, "the background task never caught up"
            time.sleep(0.02)

        assert client.get("/api/battles/top").json()["battles"]
        assert client.get("/api/health").json()["status"] == "healthy"


def test_a_crashed_replay_is_logged_and_reported_at_once(monkeypatch, caplog):
    """Not at shutdown, and not as an OpenF1 outage: replay never calls OpenF1."""
    monkeypatch.setattr(health_manager, "feed_stopped", False)

    class NoRaces:
        def locate(self, now):
            raise FileNotFoundError("no cached races")

    with TestClient(create_app(ContinuousReplay(NoRaces()))) as client:
        deadline = time.monotonic() + 10
        while not health_manager.feed_stopped:
            assert time.monotonic() < deadline, "the crash was never reported"
            time.sleep(0.02)

        assert "no cached races" in caplog.text
        health = client.get("/api/health").json()
        assert health["status"] == "unhealthy"
        assert "crashed" in health["message"]


def test_a_failed_session_poll_counts_as_an_error(monkeypatch):
    class Down:
        async def get_latest_session(self):
            raise OpenF1APIError("HTTP 503")

    health = StubHealth()
    monkeypatch.setattr(session, "openf1_client", Down())
    monkeypatch.setattr(session, "health_manager", health)

    assert asyncio.run(session.SessionManager().update_current_session()) is False
    assert health.errors == 1


def test_a_new_live_session_clears_the_pipeline(monkeypatch):
    """Gaps measured in one race must not make battles in the next."""
    class Sessions:
        """A new session on the first poll, the same one on the second."""
        polls = iter([True, False])

        class current_session:
            session_key = 1

        async def update_current_session(self):
            return next(self.polls)

        def is_session_active(self):
            return True

    class CountingPipeline(RacePipeline):
        resets = 0

        def reset(self):
            self.resets += 1
            super().reset()

    slept = []

    async def cancel_on_the_second(seconds):
        slept.append(seconds)
        if len(slept) == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(modes.asyncio, "sleep", cancel_on_the_second)
    pipeline = CountingPipeline(ReplayClock(excerpt_replay().start))

    async def drive():
        try:
            await poll_session(Sessions(), pipeline)
        except asyncio.CancelledError:
            pass

    asyncio.run(drive())
    assert pipeline.resets == 1
