"""
Pydantic models for API request/response schemas.
"""
from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, Field


class DriverState(BaseModel):
    """Current state of a driver."""
    driver_number: int
    full_name: str
    team_name: str
    position: int
    name_acronym: Optional[str] = None
    # Hex without '#', as OpenF1's /drivers gives it, e.g. "E80020"
    team_colour: Optional[str] = None
    last_lap_time_s: Optional[float] = None
    gap_to_leader_s: Optional[float] = None
    gap_to_ahead_s: Optional[float] = None
    tire_compound: Optional[str] = None
    tire_age_laps: Optional[int] = None
    pit_stops_count: int = 0
    updated_at: datetime
    gap_updated_at: Optional[datetime] = Field(
        default=None,
        description=(
            "Timestamp of the /intervals row the gaps came from. Lags updated_at "
            "because intervals refresh slower than positions; repeated across polls "
            "when no fresh interval has arrived."
        ),
    )
    data_confidence: Literal["high", "medium", "low"] = "high"


class BattleFlags(BaseModel):
    """Flags indicating special battle conditions."""
    pit_window_active: bool = False
    # True under any neutralisation: yellow, SC, VSC or red. The frontend reads
    # it by this name.
    under_yellow: bool = False
    data_quality_warning: bool = False


class ScoreBreakdown(BaseModel):
    """
    How battle_score was reached, so the UI can show its working.

    gap, closing and pace are the weighted contributions (they sum to raw);
    multiplier is the product of the condition penalties; score = raw * multiplier.
    """
    gap: float
    closing: float
    pace: float
    raw: float
    multiplier: float = 1.0
    score: float


class Battle(BaseModel):
    """A detected battle between two drivers."""
    battle_id: str = Field(..., description="Unique ID: {chaser}_{ahead}")
    chaser_driver_number: int
    ahead_driver_number: int
    chaser_position: int
    ahead_position: int
    gap_now_s: float
    closing_rate_s_per_s: Optional[float] = None
    pace_delta_s_per_lap: Optional[float] = None
    battle_score: float
    score_breakdown: Optional[ScoreBreakdown] = None
    # Championship points that change hands if the two cars swap, and the
    # ordering that weighs them in. battle_score says how good the fight is;
    # rank_score says where it goes in the list.
    points_at_stake: int = 0
    rank_score: float = 0.0
    intensity: Literal["HOT", "WATCH", "NONE"]
    explanation: str
    trend_gap_s: List[float] = Field(default_factory=list, description="Last 6 updates")
    trend_timestamps: List[datetime] = Field(default_factory=list)
    duration_updates: int = 0
    flags: BattleFlags = Field(default_factory=BattleFlags)


class SessionStatus(BaseModel):
    """Current F1 session status."""
    session_key: int
    session_name: str
    session_type: str
    session_status: Literal["started", "finished", "aborted"]
    circuit_short_name: str
    meeting_name: str
    year: Optional[int] = None
    current_lap: Optional[int] = None
    total_laps: Optional[int] = None
    track_status: Optional[Literal["green", "yellow", "red", "sc", "vsc"]] = None
    gmt_offset: str
    updated_at: datetime


class HealthStatus(BaseModel):
    """Health status of the backend service."""
    status: Literal["healthy", "degraded", "unhealthy"]
    openf1_connected: bool
    last_successful_poll_positions: Optional[datetime] = None
    last_successful_poll_laps: Optional[datetime] = None
    data_delay_seconds: float = 0.0
    active_session: bool = False
    error_count_last_minute: int = 0
    message: Optional[str] = None
