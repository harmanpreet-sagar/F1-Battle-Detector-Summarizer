"""
HTTP-level tests: every endpoint, on an app built for the test.

No lifespan runs, so these assert what the endpoints do on their own. The first
half seeds a pipeline by hand; the last serves the eight-lap race excerpt.
"""
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
import pytest

from app.clock import ReplayClock
from app.config import config
from app.main import create_app
from app.models import DriverState
from app.modes import LiveMode, StatelessReplay
from app.pipeline import RacePipeline
from app.replay.broadcast import Broadcast
from app.replay.store import SCHEMA_VERSION
from tests.replay_fixtures import excerpt_replay

REPLAY_STATUS_FIELDS = {
    "mode", "session_key", "meeting_name", "circuit", "year", "race_time", "elapsed_s", "lap",
    "total_laps", "track_status", "stoppage", "speed", "progress_pct", "next_race",
}

BASE_TIME = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


def poll_at(poll: int) -> datetime:
    """The instant poll number `poll` arrives. Seeded data carries the same."""
    return BASE_TIME + timedelta(seconds=4.0 * poll)


class SeededMode(LiveMode):
    """Live mode serving a pipeline the test fills itself."""

    def __init__(self, pipeline):
        super().__init__()
        self._pipeline = pipeline


def fresh_client():
    """A client plus the pipeline and clock backing it."""
    clock = ReplayClock(BASE_TIME)
    pipeline = RacePipeline(clock=clock, name="test")
    return TestClient(create_app(SeededMode(pipeline))), pipeline, clock


def seed_poll(pipeline, clock, poll: int):
    """Push one poll of a close, closing battle in, then run detection."""
    at = poll_at(poll)
    for number, name, position, gap, lap in (
        (1, "M. Verstappen", 1, None, 90.5),
        (44, "L. Hamilton", 2, 0.35 - 0.01 * poll, 90.0),
    ):
        pipeline.state.update_driver_state(
            DriverState(
                driver_number=number, full_name=name, team_name="Test",
                position=position, gap_to_ahead_s=gap, last_lap_time_s=lap,
                updated_at=at, gap_updated_at=at,
            )
        )
    clock.set(at)
    pipeline.detect()


def test_battles_do_not_advance_on_repeated_reads():
    """
    Duration counting must track data polls, not HTTP requests, or two open
    browser tabs would mature battles twice as fast.
    """
    client, pipeline, clock = fresh_client()
    for poll in range(config.BATTLE_MIN_DURATION_UPDATES):
        seed_poll(pipeline, clock, poll)

    first = client.get("/api/battles/top?k=5").json()
    second = client.get("/api/battles/top?k=5").json()

    assert first["count"] == 1, "expected the seeded battle to have matured"
    assert first["battles"] == second["battles"]
    assert first["detected_at"] == second["detected_at"]


def test_many_reads_do_not_mature_a_battle():
    """A battle below the threshold must not surface just because it is read."""
    client, pipeline, clock = fresh_client()
    seed_poll(pipeline, clock, 0)

    for _ in range(50):
        assert client.get("/api/battles/top?k=5").json()["count"] == 0


def test_detection_advances_only_when_the_poll_loop_runs():
    """duration_updates moves on a data poll, and only on a data poll."""
    client, pipeline, clock = fresh_client()
    for poll in range(config.BATTLE_MIN_DURATION_UPDATES):
        seed_poll(pipeline, clock, poll)

    before = client.get("/api/battles/top?k=5").json()["battles"][0]["duration_updates"]
    for _ in range(20):
        client.get("/api/battles/top?k=5")
    unchanged = client.get("/api/battles/top?k=5").json()["battles"][0]["duration_updates"]

    seed_poll(pipeline, clock, config.BATTLE_MIN_DURATION_UPDATES)
    after = client.get("/api/battles/top?k=5").json()["battles"][0]["duration_updates"]

    assert unchanged == before, "20 HTTP reads moved the counter"
    assert after == before + 1, "a real poll did not move the counter"


def test_detected_at_is_the_pipelines_clock_not_the_wall():
    """
    The endpoint reports the instant detection ran in the data's own frame.
    Under replay that is race time, which may be a year in the past.
    """
    client, pipeline, clock = fresh_client()
    seed_poll(pipeline, clock, 0)

    detected_at = client.get("/api/battles/top?k=5").json()["detected_at"]

    assert detected_at == poll_at(0).isoformat()


def test_each_app_serves_its_own_pipeline():
    """Two apps in one process share nothing, and an empty one says so."""
    client, pipeline, clock = fresh_client()
    for poll in range(config.BATTLE_MIN_DURATION_UPDATES):
        seed_poll(pipeline, clock, poll)
    empty_client, _, _ = fresh_client()

    battles = empty_client.get("/api/battles/top?k=5").json()
    assert battles["count"] == 0 and battles["battles"] == []
    assert battles["detected_at"] is None and battles["message"]
    state = empty_client.get("/api/state/latest").json()
    assert state["count"] == 0 and state["drivers"] == [] and state["message"]

    assert client.get("/api/battles/top?k=5").json()["count"] == 1


def test_live_mode_with_no_session():
    client, _, _ = fresh_client()

    assert client.get("/api/session/current").json() == {
        "session_key": None,
        "session_name": "No active session",
        "message": "No F1 session is currently active. Check back during a race weekend!",
    }


# --------------------------------------------------------------------------
# The /api prefix (1.5)
# --------------------------------------------------------------------------

def test_every_route_lives_under_api():
    """
    The container path serves the frontend at /, so nothing else may. The one
    exception is the redirect from / to /api, which exists only when no
    frontend is being served.
    """
    paths = {
        route.path for route in fresh_client()[0].app.routes
        if hasattr(route, "methods") and getattr(route, "name", None) != "root_redirect"
    }

    assert paths, "no routes registered"
    assert all(path.startswith("/api") for path in paths), sorted(paths)


def test_the_old_unprefixed_paths_are_gone():
    client, _, _ = fresh_client()

    assert client.get("/battles/top").status_code == 404
    assert client.get("/health").status_code == 404


def test_the_docs_moved_with_the_api():
    client, _, _ = fresh_client()

    assert client.get("/api/docs").status_code == 200
    assert client.get("/api/openapi.json").json()["info"]["title"] == "F1 Battle Detector API"


def test_replay_status_outside_replay_mode_says_only_the_mode():
    client, _, _ = fresh_client()

    status = client.get("/api/replay/status").json()

    assert set(status) == REPLAY_STATUS_FIELDS
    assert status.pop("mode") == "live"
    assert set(status.values()) == {None}


def test_health_reports_the_mode():
    client, _, _ = fresh_client()

    health = client.get("/api/health").json()

    assert health["mode"] == "live"
    assert health["replay"] is None


@pytest.mark.parametrize("path", ["/api/drivers/1/trend", "/api/replay/sessions"])
def test_removed_routes_are_gone(path):
    client, _, _ = fresh_client()

    assert client.get(path).status_code == 404


def test_every_response_says_how_long_the_app_took():
    client, _, _ = fresh_client()

    first = client.get("/api/health").headers["Server-Timing"]
    second = client.get("/api/health").headers["Server-Timing"]

    assert first.startswith("app;dur=")
    assert float(first.split(";dur=")[1].split(",")[0]) >= 0
    assert "first;desc=" in first and "first" not in second


# --------------------------------------------------------------------------
# The container path: the exported frontend at /, the API still at /api (1.7)
# --------------------------------------------------------------------------

def an_app_serving(directory):
    return create_app(LiveMode(), directory)


def test_the_frontend_is_served_at_the_root_and_api_still_wins(tmp_path):
    (tmp_path / "index.html").write_text("<html>dashboard</html>", encoding="utf-8")
    # A static file that collides with an API path must not shadow it.
    (tmp_path / "api").mkdir()
    (tmp_path / "api" / "health").write_text("static impostor", encoding="utf-8")

    client = TestClient(an_app_serving(str(tmp_path)))

    page = client.get("/")
    assert page.status_code == 200 and "dashboard" in page.text
    assert client.get("/api/health").json()["status"] in ("healthy", "degraded", "unhealthy")


def test_without_a_frontend_the_root_points_at_the_api(tmp_path):
    """On Vercel the backend is its own project; its root must not read as broken."""
    for directory in (None, str(tmp_path / "missing")):
        client = TestClient(an_app_serving(directory))

        response = client.get("/", follow_redirects=False)
        assert response.status_code == 307
        assert response.headers["location"] == "/api"
        assert client.get("/").json()["docs"] == "/api/docs"


# --------------------------------------------------------------------------
# Serving the replay statelessly, as on Vercel
# --------------------------------------------------------------------------

def excerpt_at(tick: int):
    """A client watching the excerpt just after `tick`, its broadcast, and that moment."""
    replay = excerpt_replay()
    broadcast = Broadcast([replay], speed=1, epoch=replay.start)
    moment = broadcast.epoch + timedelta(seconds=tick * replay.tick_s + 0.3)
    return TestClient(create_app(StatelessReplay(broadcast, now=lambda: moment))), broadcast, moment


def test_endpoints_serve_the_replay_without_a_background_task():
    client, broadcast, moment = excerpt_at(200)

    battles = client.get("/api/battles/top?k=5&min_intensity=WATCH").json()
    position = broadcast.locate(moment)
    # Detection ran at the race time of the current tick, not at the wall.
    assert battles["detected_at"] == broadcast.replay(0).tick_time(position.tick).isoformat()
    assert battles["battles"], "no battles served at a moment the excerpt has them"
    assert battles["battles"][0]["chaser_name"]

    session = client.get("/api/session/current").json()
    assert session["session_key"] == 9928
    assert 1 <= session["current_lap"] <= session["total_laps"]

    state = client.get("/api/state/latest").json()
    assert state["count"] == 20
    order = [driver["position"] for driver in state["drivers"]]
    assert order == sorted(order)


def test_battles_are_cut_to_k_and_to_the_minimum_intensity():
    client, _, _ = excerpt_at(200)

    everything = client.get("/api/battles/top?k=20&min_intensity=NONE").json()
    one = client.get("/api/battles/top?k=1&min_intensity=NONE").json()
    hot = client.get("/api/battles/top?k=20&min_intensity=hot").json()

    assert one["battles"] == everything["battles"][:1]
    assert one["total_detected"] == everything["total_detected"]
    assert hot["battles"] == [b for b in everything["battles"] if b["intensity"] == "HOT"]


def test_battle_cards_name_both_cars_and_their_tyres():
    client, _, _ = excerpt_at(200)
    battles = client.get("/api/battles/top?k=5").json()["battles"]

    assert battles
    for battle in battles:
        for side in ("chaser", "ahead"):
            assert len(battle[f"{side}_acronym"]) == 3
            assert len(battle[f"{side}_team_colour"]) == 6
            assert battle[f"{side}_tyre"]["compound"] in ("SOFT", "MEDIUM", "HARD")
            assert battle[f"{side}_tyre"]["age_laps"] >= 0


def test_replay_status_says_where_the_broadcast_is():
    client, broadcast, moment = excerpt_at(300)

    status = client.get("/api/replay/status").json()
    position, replay = broadcast.locate(moment), broadcast.replay(0)

    assert set(status) == REPLAY_STATUS_FIELDS
    assert status["mode"] == "replay"
    assert status["session_key"] == 9928
    assert status["meeting_name"] == "Hungarian Grand Prix"
    assert status["circuit"] == "Hungaroring"
    assert status["year"] == 2025
    assert status["race_time"] == position.race_time.isoformat()
    assert status["lap"] == replay.lap_at(position.race_time)
    assert status["total_laps"] == replay.total_laps
    assert status["track_status"] == "green"
    assert status["speed"] == 1
    assert 0 < status["progress_pct"] < 100
    # One race in the playlist, so the next race is the same one again.
    assert status["next_race"]["session_key"] == 9928


def test_the_status_and_the_session_agree():
    client, _, _ = excerpt_at(300)

    status = client.get("/api/replay/status").json()
    session = client.get("/api/session/current").json()

    assert session["current_lap"] == status["lap"]
    assert session["total_laps"] == status["total_laps"]
    assert session["track_status"] == status["track_status"]


def test_health_reports_the_replay_position():
    client, broadcast, moment = excerpt_at(300)

    health = client.get("/api/health").json()

    assert health["status"] == "healthy"
    assert health["mode"] == "replay"
    assert health["replay"]["session_key"] == 9928
    assert health["replay"]["race_time"] == broadcast.locate(moment).race_time.isoformat()
    assert health["replay"]["schema_version"] == SCHEMA_VERSION
    assert health["replay"]["manifest_schema_version"] == SCHEMA_VERSION
