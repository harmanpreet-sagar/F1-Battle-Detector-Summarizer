"""
The /api endpoints: pure reads of the mode chosen at startup.

Detection runs as data arrives, never because someone asked, so a response
does not depend on who is asking or how often.
"""
from typing import Dict

from fastapi import APIRouter, Request

from app.models import Battle
from app.modes import Mode
from app.pipeline import RacePipeline

VERSION = "0.1.0"

INTENSITY_RANK = {"HOT": 2, "WATCH": 1, "NONE": 0}

api = APIRouter(prefix="/api")


def mode_of(request: Request) -> Mode:
    return request.app.state.mode


@api.get("")
async def root(request: Request):
    """What this is, and where the docs are."""
    return {
        "message": "F1 Battle Detector API",
        "version": VERSION,
        "mode": mode_of(request).name,
        "docs": "/api/docs",
    }


@api.get("/health")
async def health(request: Request):
    """Health check, plus which mode is serving and where replay is."""
    return mode_of(request).health()


@api.get("/replay/status")
async def get_replay_status(request: Request):
    """
    Where the broadcast is: race, race time, lap, track status, speed.

    Outside replay mode every field but `mode` is null.
    """
    mode = mode_of(request)
    return {"mode": mode.name, **mode.replay_status()}


@api.get("/session/current")
async def get_current_session(request: Request):
    """Get current active F1 session."""
    return mode_of(request).session()


@api.get("/state/latest")
async def get_latest_state(request: Request):
    """Get latest state for all drivers, in running order."""
    states = sorted(mode_of(request).pipeline().current_states(), key=lambda s: s.position)

    if not states:
        return {
            "drivers": [],
            "count": 0,
            "message": "No driver data available. Waiting for active session.",
        }

    return {
        "drivers": [s.model_dump() for s in states],
        "count": len(states),
        "updated_at": states[0].updated_at.isoformat(),
    }


@api.get("/battles/top")
async def get_top_battles(request: Request, k: int = 5, min_intensity: str = "WATCH"):
    """Get top K battles filtered by minimum intensity (HOT, WATCH or NONE)."""
    pipeline = mode_of(request).pipeline()

    if pipeline.detected_at is None:
        return {
            "battles": [],
            "count": 0,
            "message": "No driver data available. Waiting for active session with position data.",
            "updated_at": None,
            "detected_at": None,
        }

    detected = pipeline.latest_battles()
    threshold = INTENSITY_RANK.get(min_intensity.upper(), INTENSITY_RANK["WATCH"])
    top = [b for b in detected if INTENSITY_RANK[b.intensity] >= threshold][:k]
    states = pipeline.current_states()

    return {
        "battles": [battle_card(battle, pipeline) for battle in top],
        "count": len(top),
        "total_detected": len(detected),
        # How fresh the F1 data is, which the client shows as its connection
        # status; detected_at is when this result was computed.
        "updated_at": states[0].updated_at.isoformat() if states else None,
        "detected_at": pipeline.detected_at.isoformat(),
    }


def battle_card(battle: Battle, pipeline: RacePipeline) -> Dict:
    """A battle plus the names, colours and tyres of both cars."""
    card = battle.model_dump()
    for side, number in (
        ("chaser", battle.chaser_driver_number),
        ("ahead", battle.ahead_driver_number),
    ):
        info = pipeline.driver_info(number)
        if not info:
            continue
        card[f"{side}_name"] = info["full_name"]
        card[f"{side}_team"] = info["team_name"]
        card[f"{side}_acronym"] = info["name_acronym"]
        card[f"{side}_team_colour"] = info["team_colour"]
        card[f"{side}_tyre"] = {
            "compound": info["tire_compound"],
            "age_laps": info["tire_age_laps"],
            "pit_stops": info["pit_stops_count"],
        }
    return card
