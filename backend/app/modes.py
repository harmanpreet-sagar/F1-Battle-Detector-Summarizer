"""
What the API is serving, chosen once at startup.

A mode answers "give me the pipeline" and "give me the session", so no request
handler has to know where the data comes from:

- StatelessReplay rebuilds the broadcast on every request (Vercel)
- ContinuousReplay follows the broadcast in a background task (Docker, uvicorn)
- LiveMode polls OpenF1 in background tasks
"""
from typing import Callable, Coroutine, Dict, List, Optional
import asyncio
import logging

from app.clock import ReplayClock, WallClock, utcnow
from app.config import config
from app.health import get_health_status, health_manager
from app.pipeline import RacePipeline
from app.replay.broadcast import Broadcast, get_broadcast
from app.replay.store import SCHEMA_VERSION
from app.session import SessionManager
from app.sources import DataSource, LiveSource, ReplaySource

logger = logging.getLogger(__name__)


class Mode:
    """What every mode can be asked. `name` is its DATA_MODE value."""

    name: str

    def pipeline(self) -> RacePipeline:
        """The pipeline holding the race as it stands now."""
        raise NotImplementedError

    def session(self) -> Dict:
        """The body of GET /api/session/current."""
        raise NotImplementedError

    def replay_status(self) -> Dict:
        """The body of GET /api/replay/status, less the mode."""
        raise NotImplementedError

    def health(self) -> Dict:
        """The body of GET /api/health."""
        return {**get_health_status(), "mode": self.name, "replay": None}

    def background_jobs(self) -> List[Coroutine]:
        """Coroutines to run for as long as the server is up."""
        return []


class ReplayMode(Mode):
    """The cached races on the broadcast schedule, however they are computed."""

    name = "replay"

    def __init__(self, broadcast: Optional[Broadcast] = None, now: Callable = utcnow):
        self._broadcast = broadcast
        self._now = now

    @property
    def broadcast(self) -> Broadcast:
        # Looked up on use, not at startup: building it reads the race cache.
        return self._broadcast or get_broadcast()

    def session(self) -> Dict:
        return self.broadcast.session_at(self._now()).model_dump()

    def replay_status(self) -> Dict:
        return self.broadcast.status_at(self._now())

    def health(self) -> Dict:
        body = super().health()
        if health_manager.feed_stopped:
            return body  # the broadcast may be what crashed, so do not ask it
        position = self.broadcast.locate(self._now())
        manifest = self.broadcast.replay(position.index).archive.manifest
        return {
            **body,
            "replay": {
                "session_key": position.session_key,
                "race_time": position.race_time.isoformat(),
                "progress_pct": round(position.progress * 100, 1),
                "races": len(self.broadcast.slots),
                # The cache format this build reads, and the one the race on
                # air was written with.
                "schema_version": SCHEMA_VERSION,
                "manifest_schema_version": manifest.schema_version,
            },
        }


class StatelessReplay(ReplayMode):
    """Rebuilds the pipeline per request, for hosts that freeze in between."""

    def pipeline(self) -> RacePipeline:
        return self.broadcast.build_pipeline(self._now())

    def health(self) -> Dict:
        # No loop exists to have recorded a poll, and health would read that as
        # an outage. Data built on demand is current by construction.
        health_manager.record_successful_position_poll()
        health_manager.active_session = True
        return super().health()


class ContinuousReplay(ReplayMode):
    """Keeps one pipeline, advanced in the background as the race plays."""

    def __init__(self, broadcast: Optional[Broadcast] = None, now: Callable = utcnow):
        super().__init__(broadcast, now)
        # ReplaySource moves this clock to race time before every tick.
        self._pipeline = RacePipeline(clock=ReplayClock(now()), name="replay")

    def pipeline(self) -> RacePipeline:
        return self._pipeline

    def background_jobs(self) -> List[Coroutine]:
        source = ReplaySource(self._pipeline.clock, broadcast=self._broadcast, wall=self._now)
        return [run_source(source, self._pipeline)]


class LiveMode(Mode):
    """Whatever session OpenF1 says is running."""

    name = "live"

    def __init__(self):
        self._sessions = SessionManager()
        self._pipeline = RacePipeline(clock=WallClock(), name="live")

    def pipeline(self) -> RacePipeline:
        return self._pipeline

    def session(self) -> Dict:
        session = self._sessions.get_current_session()
        if session:
            return session.model_dump()
        return {
            "session_key": None,
            "session_name": "No active session",
            "message": "No F1 session is currently active. Check back during a race weekend!",
        }

    def replay_status(self) -> Dict:
        # Every field present but null, so the frontend can call this
        # unconditionally and decide what to draw from the mode.
        return dict.fromkeys((
            "session_key", "meeting_name", "circuit", "year", "race_time",
            "elapsed_s", "lap", "total_laps", "track_status", "stoppage", "speed",
            "progress_pct", "next_race",
        ))

    def background_jobs(self) -> List[Coroutine]:
        source = LiveSource(self._pipeline.clock, self._sessions)
        return [
            poll_session(self._sessions, self._pipeline),
            run_source(source, self._pipeline),
        ]


async def run_source(source: DataSource, pipeline: RacePipeline) -> None:
    """
    Feed a source into a pipeline, detecting once per tick.

    A crash is logged and reported here: nothing awaits this task until
    shutdown, so an exception left to escape would go unseen until then.
    """
    logger.info(f"Running {source.name} source into '{pipeline.name}' pipeline")
    health_manager.feed_stopped = False
    try:
        async for tick in source.ticks():
            pipeline.ingest(tick)
            pipeline.detect()
    except Exception:
        logger.exception(f"The {source.name} source crashed; no more data will arrive")
        health_manager.feed_stopped = True


async def poll_session(sessions: SessionManager, pipeline: RacePipeline) -> None:
    """Track the current OpenF1 session, clearing the pipeline when it changes."""
    while True:
        # Handles its own errors: a failed poll keeps the session it had.
        if await sessions.update_current_session():
            logger.info(f"New session {sessions.current_session.session_key} - clearing driver state and battles")
            pipeline.reset()
        health_manager.active_session = sessions.is_session_active()
        await asyncio.sleep(config.POLL_SESSION_INTERVAL_S)


def choose_mode(data_mode: str, stateless: bool) -> Mode:
    """The mode for DATA_MODE and DEMO_STATELESS."""
    if data_mode == "live":
        if stateless:
            raise ValueError(
                "DATA_MODE=live needs a process that stays up to poll OpenF1, so it cannot "
                "run stateless (DEMO_STATELESS=true, or on Vercel). Use DATA_MODE=replay."
            )
        return LiveMode()
    return StatelessReplay() if stateless else ContinuousReplay()
