"""
Settings, read from environment variables (and backend/.env) with defaults.

backend/.env.example documents the ones worth changing.
"""
import os
from pathlib import Path
from typing import List, Optional

from dotenv import load_dotenv

# override=False: a real environment variable always beats backend/.env, so
# Docker, CI and a one-off `DATA_MODE=live uvicorn ...` mean what they say.
load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)


DATA_MODES = ("replay", "live")


def env(name: str, default):
    """An environment variable converted to its default's type. For booleans use env_flag."""
    raw = os.getenv(name)
    return default if raw is None else type(default)(raw)


def env_flag(name: str, default: bool) -> bool:
    """A boolean environment variable, tolerating the usual spellings."""
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def resolve_data_mode() -> str:
    """
    Where race data comes from: the cached races (replay) or OpenF1 (live).

    Replay is the default because it needs neither the network nor a token.
    """
    raw = os.getenv("DATA_MODE") or "replay"
    mode = raw.strip().lower()
    if mode not in DATA_MODES:
        raise ValueError(f"DATA_MODE={raw!r} is not valid; use one of: {', '.join(DATA_MODES)}")
    return mode


def resolve_stateless() -> bool:
    """
    Whether to rebuild the race on each request instead of in the background.

    A serverless host freezes the process between requests, so a background
    loop never advances there. On by default under Vercel (which sets
    VERCEL=1), off everywhere else.
    """
    return env_flag("DEMO_STATELESS", default=bool(os.getenv("VERCEL")))


class Config:
    """Application configuration."""

    # -- What is served, and how ------------------------------------------

    DATA_MODE: str = resolve_data_mode()
    DEMO_STATELESS: bool = resolve_stateless()

    # The exported frontend (`NEXT_OUTPUT=export npm run build` -> out/), served
    # at / beside /api so the container is one same-origin app. Unset on Vercel,
    # where the frontend is its own project.
    FRONTEND_DIR: Optional[str] = os.getenv("FRONTEND_DIR") or None

    CORS_ORIGINS: List[str] = env(
        "CORS_ORIGINS", "http://localhost:3000,http://localhost:3001"
    ).split(",")
    # Preview deployments get a new hostname on every push, which no fixed list
    # can cover. backend/vercel.json sets this.
    CORS_ORIGIN_REGEX: Optional[str] = os.getenv("CORS_ORIGIN_REGEX") or None

    LOG_LEVEL: str = env("LOG_LEVEL", "INFO")

    # -- Replay: the cache ------------------------------------------------

    # Where `python -m app.ingest` writes and replay reads. Relative paths
    # resolve against backend/, not the working directory.
    REPLAY_DATA_DIR: str = env("REPLAY_DATA_DIR", "./data/sessions")
    # OpenF1's free tier serves a session only after its live window closes,
    # at date_end + 30 min. The buffer avoids half-fetching at that boundary.
    INGEST_MIN_SESSION_AGE_MIN: float = env("INGEST_MIN_SESSION_AGE_MIN", 45.0)
    # Pause between the sequential endpoint fetches of one ingest run.
    INGEST_REQUEST_PAUSE_S: float = env("INGEST_REQUEST_PAUSE_S", 1.0)

    # -- Replay: playback -------------------------------------------------

    # Session keys to play, in order, looping forever. Empty means every
    # cached race, oldest first.
    REPLAY_PLAYLIST: List[int] = [
        int(key) for key in env("REPLAY_PLAYLIST", "").replace(" ", "").split(",") if key
    ]
    # Race seconds per wall second.
    REPLAY_SPEED: float = env("REPLAY_SPEED", 5.0)
    # The wall-clock instant the playlist started. Fixed rather than
    # per-process, so every viewer and every instance sees the same moment.
    REPLAY_EPOCH: str = env("REPLAY_EPOCH", "2026-01-01T00:00:00+00:00")
    # Race time with no events for longer than this is a stoppage (red flag),
    # which plays back in REPLAY_QUIET_PLAYBACK_S wall seconds.
    REPLAY_QUIET_GAP_S: float = env("REPLAY_QUIET_GAP_S", 60.0)
    REPLAY_QUIET_PLAYBACK_S: float = env("REPLAY_QUIET_PLAYBACK_S", 5.0)
    # Laps without a position or interval row before a car counts as retired.
    REPLAY_RETIREMENT_LAPS: int = env("REPLAY_RETIREMENT_LAPS", 2)
    # Ticks detected per request when stateless, after HISTORY_MAX_LEN ticks of
    # warm-up. Must exceed BATTLE_GAP_TREND_WINDOW * 3 (gaps refresh about every
    # third tick) or no battle gathers enough distinct samples to be shown.
    REPLAY_WINDOW_TICKS: int = env("REPLAY_WINDOW_TICKS", 48)

    # -- OpenF1 (live mode and ingest) ------------------------------------

    OPENF1_BASE_URL: str = env("OPENF1_BASE_URL", "https://api.openf1.org/v1")
    # Needed only for live data, which is behind OpenF1's paid Sponsor tier.
    OPENF1_API_TOKEN: Optional[str] = os.getenv("OPENF1_API_TOKEN") or None
    OPENF1_TIMEOUT_S: float = env("OPENF1_TIMEOUT_S", 5.0)
    OPENF1_MAX_RETRIES: int = env("OPENF1_MAX_RETRIES", 3)
    # First wait between attempts; it doubles each time. A 429 that says how
    # long to wait (Retry-After) is taken at its word instead.
    OPENF1_RETRY_BASE_S: float = env("OPENF1_RETRY_BASE_S", 2.0)
    # A CA bundle to use instead of httpx's own. Needed only behind something
    # that intercepts TLS, such as a corporate proxy or HTTPS-scanning antivirus.
    OPENF1_CA_BUNDLE: Optional[str] = os.getenv("OPENF1_CA_BUNDLE") or None
    # Makes the project identifiable in OpenF1's logs.
    OPENF1_USER_AGENT: str = env(
        "OPENF1_USER_AGENT",
        "f1-battle-detector/0.1 (+https://github.com/harmanpreet-sagar/F1-Battle-Detector-Summarizer)",
    )

    # Live polling cadence. Replay ticks on the same grid.
    POLL_POSITIONS_INTERVAL_S: float = env("POLL_POSITIONS_INTERVAL_S", 1.5)
    POLL_LAPS_INTERVAL_S: float = env("POLL_LAPS_INTERVAL_S", 10.0)
    POLL_SESSION_INTERVAL_S: float = env("POLL_SESSION_INTERVAL_S", 30.0)

    # -- Battle detection -------------------------------------------------

    BATTLE_GAP_TREND_WINDOW: int = env("BATTLE_GAP_TREND_WINDOW", 6)
    BATTLE_PACE_TREND_WINDOW: int = env("BATTLE_PACE_TREND_WINDOW", 3)
    BATTLE_MAX_GAP_S: float = env("BATTLE_MAX_GAP_S", 3.0)
    # Distinct gap readings a battle must survive before it is shown.
    BATTLE_MIN_DURATION_UPDATES: int = env("BATTLE_MIN_DURATION_UPDATES", 3)
    # How long a battle survives without being re-detected.
    BATTLE_EVICTION_S: float = env("BATTLE_EVICTION_S", 30.0)
    BATTLE_WATCH_SCORE: float = env("BATTLE_WATCH_SCORE", 0.55)
    BATTLE_WATCH_GAP_S: float = env("BATTLE_WATCH_GAP_S", 1.8)
    BATTLE_HOT_SCORE: float = env("BATTLE_HOT_SCORE", 0.70)
    BATTLE_HOT_GAP_S: float = env("BATTLE_HOT_GAP_S", 1.2)

    # -- Driver state -----------------------------------------------------

    # States kept per driver: ~90s at a 1.5s poll. Longer than the gap trend
    # window because pace delta reads the whole history.
    HISTORY_MAX_LEN: int = env("HISTORY_MAX_LEN", 60)
    # Row age at which confidence drops to medium, then to low.
    DATA_CONFIDENCE_MEDIUM_S: float = env("DATA_CONFIDENCE_MEDIUM_S", 3.0)
    DATA_STALE_THRESHOLD_S: float = env("DATA_STALE_THRESHOLD_S", 5.0)
    # /intervals refreshes about every 4s; this allows ~3 missed refreshes.
    INTERVAL_STALE_THRESHOLD_S: float = env("INTERVAL_STALE_THRESHOLD_S", 12.0)


config = Config()
