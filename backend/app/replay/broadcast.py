"""
One shared replay that every viewer watches, as a pure function of the wall.

No process on Vercel keeps a replay running between requests, so the schedule
is arithmetic instead of state:

    playlist_duration = sum(race playback durations)
    offset            = (wall_now - REPLAY_EPOCH) mod playlist_duration
    (race, race_time) = locate(offset)

A request works out where the broadcast is, replays the last
REPLAY_WINDOW_TICKS ticks of that race into a throwaway RacePipeline and serves
what falls out. Every visitor sees the same moment of the same race, and a cold
start is indistinguishable from a warm one. The container path follows the same
schedule through ReplaySource, with one long-running pipeline.

A race's playback duration is its race time divided by REPLAY_SPEED, except
that a stoppage (no events for longer than REPLAY_QUIET_GAP_S, i.e. a red flag)
plays back in REPLAY_QUIET_PLAYBACK_S wall seconds.
"""
from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import accumulate
from typing import Dict, List, Optional, Sequence, Tuple, Union
import logging

from app.clock import ReplayClock, ensure_utc
from app.config import config
from app.models import SessionStatus
from app.pipeline import RacePipeline
from app.replay.engine import RaceReplay, play
from app.replay.manifest import Manifest, PlaybackSummary
from app.replay.store import SessionArchive, SessionStore
from app.replay.timeline import playback_summary
from app.state import parse_openf1_timestamp

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------
# One race's place in the playlist
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Segment:
    """A stretch of playback mapping wall seconds linearly onto race seconds."""
    wall_start: float
    wall_end: float
    race_start: float
    race_end: float
    quiet: bool = False

    def race_at(self, wall_s: float) -> float:
        span = self.wall_end - self.wall_start
        if span <= 0:
            return self.race_end
        fraction = (wall_s - self.wall_start) / span
        return self.race_start + fraction * (self.race_end - self.race_start)


def playback_segments(
    summary: PlaybackSummary, speed: float, quiet_playback_s: float
) -> List[Segment]:
    """Wall-to-race mapping for one race, with stoppages compressed."""
    segments: List[Segment] = []
    wall = race = 0.0

    def run_to(race_end: float, wall_length: float, quiet: bool = False) -> None:
        nonlocal wall, race
        segments.append(Segment(wall, wall + wall_length, race, race_end, quiet))
        wall += wall_length
        race = race_end

    for quiet_start, quiet_end in summary.quiet_periods:
        stops = (quiet_start - summary.start).total_seconds()
        resumes = (quiet_end - summary.start).total_seconds()
        # Only worth compressing if it would otherwise take longer.
        if (resumes - stops) / speed <= quiet_playback_s:
            continue
        if stops > race:
            run_to(stops, (stops - race) / speed)
        run_to(resumes, quiet_playback_s, quiet=True)

    race_total = (summary.end - summary.start).total_seconds()
    if race_total > race or not segments:
        run_to(race_total, (race_total - race) / speed)
    return segments


class _Slot:
    """
    One race in the playlist.

    Given an archive, the schedule comes from the summary in its manifest and
    the race is indexed the first time the broadcast reaches it, so a cold
    instance pays for the race on air, not for the playlist.
    """

    def __init__(
        self,
        race: Union[RaceReplay, SessionArchive],
        speed: float,
        quiet_playback_s: float,
    ):
        self._replay: Optional[RaceReplay] = None
        if isinstance(race, RaceReplay):
            self._replay = race
            self.archive = race.archive
            summary = playback_summary(race.timeline)
        else:
            self.archive = race
            summary = race.manifest.playback
        self._segments = playback_segments(summary, speed, quiet_playback_s)
        self._wall_ends = [segment.wall_end for segment in self._segments]
        self.wall_duration = self._wall_ends[-1]

    def locate(self, wall_s: float) -> Tuple[float, bool]:
        """Race seconds at `wall_s` into playback, and whether that is a stoppage."""
        index = min(bisect_right(self._wall_ends, wall_s), len(self._segments) - 1)
        segment = self._segments[index]
        return segment.race_at(wall_s), segment.quiet

    @property
    def loaded(self) -> bool:
        return self._replay is not None

    @property
    def replay(self) -> RaceReplay:
        if self._replay is None:
            self._replay = RaceReplay(self.archive)
        return self._replay


# --------------------------------------------------------------------------
# The broadcast
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class BroadcastPosition:
    """Where the broadcast is at one wall-clock instant."""
    cycle: int              # completed passes through the playlist
    index: int              # race within the playlist
    session_key: int
    race_time: datetime
    tick: int
    progress: float         # 0..1 through this race's playback
    stoppage: bool          # inside a compressed quiet period

    @property
    def run(self) -> Tuple[int, int]:
        """Identifies one playing of one race; it changes when a race starts over."""
        return (self.cycle, self.index)


class Broadcast:
    """The playlist, its speed and its epoch: everything needed to locate."""

    def __init__(
        self,
        races: Sequence[Union[RaceReplay, SessionArchive]],
        speed: Optional[float] = None,
        epoch: Optional[datetime] = None,
        quiet_playback_s: Optional[float] = None,
    ):
        if not races:
            raise ValueError("a broadcast needs at least one cached race")
        self.speed = speed or config.REPLAY_SPEED
        if self.speed <= 0:
            raise ValueError(f"REPLAY_SPEED must be positive, not {self.speed}")
        self.epoch = ensure_utc(epoch or parse_openf1_timestamp(config.REPLAY_EPOCH))
        quiet = config.REPLAY_QUIET_PLAYBACK_S if quiet_playback_s is None else quiet_playback_s

        self.slots = [_Slot(race, self.speed, quiet) for race in races]
        self._slot_ends = list(accumulate(slot.wall_duration for slot in self.slots))
        self.duration_s = self._slot_ends[-1]

    @classmethod
    def from_store(
        cls,
        store: Optional[SessionStore] = None,
        playlist: Optional[Sequence[int]] = None,
    ) -> "Broadcast":
        """The configured playlist (every cached race, if empty), read from the cache."""
        store = store or SessionStore()
        keys = list(config.REPLAY_PLAYLIST if playlist is None else playlist) or store.session_keys()
        if not keys:
            raise FileNotFoundError(
                f"no cached races under {store.root}; "
                "run `python -m app.ingest --year 2025 --round 14` first"
            )
        broadcast = cls([_schedulable(store.load(key)) for key in keys])
        logger.info(
            "Replay broadcast: %d race(s) %s at %gx, %.0f minutes a loop",
            len(keys), keys, broadcast.speed, broadcast.duration_s / 60,
        )
        return broadcast

    def locate(self, now: datetime) -> BroadcastPosition:
        elapsed = (ensure_utc(now) - self.epoch).total_seconds()
        cycle, offset = divmod(elapsed, self.duration_s)

        index = min(bisect_right(self._slot_ends, offset), len(self.slots) - 1)
        slot = self.slots[index]
        within = offset - (self._slot_ends[index] - slot.wall_duration)

        race_s, stoppage = slot.locate(within)
        replay = slot.replay
        race_time = replay.start + timedelta(seconds=race_s)
        return BroadcastPosition(
            cycle=int(cycle),
            index=index,
            session_key=replay.session_key,
            race_time=race_time,
            tick=replay.tick_at(race_time),
            progress=min(1.0, within / slot.wall_duration) if slot.wall_duration else 1.0,
            stoppage=stoppage,
        )

    def replay(self, index: int) -> RaceReplay:
        return self.slots[index].replay

    def next_race(self, position: BroadcastPosition) -> Manifest:
        """The next race's manifest. Naming it must not index it."""
        return self.slots[(position.index + 1) % len(self.slots)].archive.manifest

    def build_pipeline(self, now: datetime) -> RacePipeline:
        """
        A pipeline holding the broadcast as of `now`, built from scratch.

        The last REPLAY_WINDOW_TICKS ticks are detected, which rebuilds the
        battle tracker's memory. Before them, HISTORY_MAX_LEN ticks are only
        ingested, so that even the window's first detection sees the full
        driver history a long-running pipeline would; pace delta reads all of
        it, and scores differently on a short one.

        One difference from a continuous run remains: `duration_updates`
        counts gap samples inside the window, not since the battle began.
        """
        position = self.locate(now)
        replay = self.replay(position.index)
        detect_from = max(0, position.tick - config.REPLAY_WINDOW_TICKS + 1)
        first = max(0, detect_from - config.HISTORY_MAX_LEN)

        pipeline = RacePipeline(clock=ReplayClock(replay.tick_time(first)), name="replay")
        return play(pipeline, replay, first, position.tick, detect_from=detect_from)

    def session_at(self, now: datetime) -> SessionStatus:
        """The session the broadcast is showing, with its real lap count."""
        position = self.locate(now)
        replay = self.replay(position.index)
        manifest = replay.archive.manifest
        race = race_summary(manifest)
        return SessionStatus(
            session_key=replay.session_key,
            session_name=manifest.session_name or "Race",
            session_type="Race",
            session_status="started",
            circuit_short_name=race["circuit"],
            meeting_name=race["meeting_name"],
            year=manifest.year,
            current_lap=replay.lap_at(position.race_time),
            total_laps=replay.total_laps,
            track_status=replay.track_status_at(position.race_time),
            gmt_offset=manifest.gmt_offset,
            updated_at=position.race_time,
        )

    def status_at(self, now: datetime) -> Dict:
        """What GET /api/replay/status reports: where the broadcast is."""
        position = self.locate(now)
        replay = self.replay(position.index)
        return {
            **race_summary(replay.archive.manifest),
            "race_time": position.race_time.isoformat(),
            # Since lights out, which is what the header's race clock shows.
            "elapsed_s": round((position.race_time - replay.start).total_seconds(), 1),
            "lap": replay.lap_at(position.race_time),
            "total_laps": replay.total_laps,
            "track_status": replay.track_status_at(position.race_time),
            "stoppage": position.stoppage,
            "speed": self.speed,
            "progress_pct": round(position.progress * 100, 1),
            "next_race": race_summary(self.next_race(position)),
        }


def race_summary(manifest: Manifest) -> Dict:
    """A race's identity, as the API names it."""
    circuit = manifest.circuit or "Unknown"
    return {
        "session_key": manifest.session_key,
        "meeting_name": manifest.meeting_name or f"{manifest.year or ''} {circuit}".strip(),
        "circuit": circuit,
        "year": manifest.year,
    }


def _schedulable(archive: SessionArchive) -> Union[RaceReplay, SessionArchive]:
    """
    The archive itself when its manifest's playback summary fits the current
    settings; otherwise the race, indexed now to find out.
    """
    summary = archive.manifest.playback
    if summary and summary.applies(config.REPLAY_QUIET_GAP_S, config.REPLAY_RETIREMENT_LAPS):
        return archive
    logger.warning(
        "Race %s has no playback summary for these settings, so it is indexed now. "
        "`python -m app.ingest --refresh-playback` stores one.",
        archive.session_key,
    )
    return RaceReplay(archive)


_broadcast: Optional[Broadcast] = None


def get_broadcast() -> Broadcast:
    """The configured broadcast, built once per process so warm requests reuse it."""
    global _broadcast
    if _broadcast is None:
        _broadcast = Broadcast.from_store()
    return _broadcast
