"""
Race control's message feed, reduced to one track status.

`race_control` is a list of messages, not a status field. This decides which
messages say something about the whole track, and folds them into the moments
the status changed.
"""
from datetime import datetime
from typing import Dict, Iterator, List, NamedTuple, Optional, Sequence
import re

from app.replay.events import LapCompletedEvent, TrackStatusEvent
from app.state import parse_openf1_timestamp

NEUTRALISED = ("sc", "vsc", "red")


def track_status_from(row: Dict) -> Optional[str]:
    """
    Map one `race_control` row to green | yellow | red | sc | vsc, or None if
    it says nothing about the track.
    """
    message = (row.get("message") or "").strip().upper()
    category = (row.get("category") or "").strip()
    flag = (row.get("flag") or "").strip().upper()
    scope = (row.get("scope") or "").strip()

    if flag == "RED":
        return "red"

    # The pit exit light goes green whenever the pit lane opens, including
    # behind a safety car, so it is not a green track.
    if "PIT EXIT" in message:
        return None

    # A start behind the safety car is filed under "Other", not SafetyCar:
    # "RACE WILL START BEHIND THE SAFETY CAR", "FORMATION LAP WILL BE STARTED
    # BEHIND THE SAFETY CAR". A standing start after it releases the track at
    # lights out; a rolling start needs the laps to place, see _status_messages.
    if re.search(r"\bSTART(ED)? BEHIND THE SAFETY CAR", message):
        return "sc"
    if message == "STANDING START":
        return "green"

    if _deploys_safety_car(category, message):
        # These two announce an intention: the track stays neutralised until
        # the green flag that follows.
        if "ENDING" in message or "IN THIS LAP" in message:
            return None
        return "vsc" if "VIRTUAL" in message or "VSC" in message else "sc"

    if flag in ("GREEN", "CLEAR", "CHEQUERED"):
        return "green"

    # A driver-scoped yellow is about one car, not the track.
    if flag in ("YELLOW", "DOUBLE YELLOW") and scope != "Driver":
        return "yellow"

    return None


def _deploys_safety_car(category: str, message: str) -> bool:
    """
    Only the SafetyCar category deploys one. Steward notices use the phrase
    too ("... NOTED - SAFETY CAR INFRINGEMENT") and must not. A row with no
    category falls back to how deployments are always worded.
    """
    if category:
        return category == "SafetyCar"
    return message.startswith(("SAFETY CAR", "VIRTUAL SAFETY CAR"))


class _StatusMessage(NamedTuple):
    at: datetime
    status: str
    scope: str


def track_status_events(
    rows: Sequence[Dict], start: datetime, lap_events: Sequence[LapCompletedEvent]
) -> List[TrackStatusEvent]:
    """
    The moments the track status changed.

    The first event is always at `start`, carrying whatever race control had
    said by then, so the pipeline has a status from its first tick.
    """
    messages = sorted(_status_messages(rows, lap_events), key=lambda message: message.at)

    status = "green"
    for message in messages:
        if message.at <= start:
            status = _apply(status, message)

    events = [TrackStatusEvent(at=start, status=status)]
    for message in messages:
        if message.at <= start:
            continue
        changed = _apply(status, message)
        if changed != status:
            status = changed
            events.append(TrackStatusEvent(at=message.at, status=status))
    return events


def _status_messages(
    rows: Sequence[Dict], lap_events: Sequence[LapCompletedEvent]
) -> Iterator[_StatusMessage]:
    """The messages that say something about the track, dated."""
    for row in rows:
        at = parse_openf1_timestamp(row.get("date"))
        if at is None:
            continue

        if (row.get("message") or "").strip().upper() == "ROLLING START":
            # Race control sends nothing when the racing starts. It starts
            # when the leader completes the lap this was announced on.
            released = _end_of_lap(lap_events, at, row.get("lap_number"))
            if released is not None:
                yield _StatusMessage(released, "green", "Track")
            continue

        status = track_status_from(row)
        if status is not None:
            yield _StatusMessage(at, status, (row.get("scope") or "Track").strip())


def _apply(current: str, message: _StatusMessage) -> str:
    """
    The status after `message`.

    Only something track-wide can end a safety car, VSC or red flag. Sector
    yellows and "CLEAR IN TRACK SECTOR n" keep arriving while the safety car
    circulates, and must not restart battle detection.
    """
    if current in NEUTRALISED and (message.scope == "Sector" or message.status == "yellow"):
        return current
    return message.status


def _end_of_lap(
    lap_events: Sequence[LapCompletedEvent], after: datetime, lap_number: Optional[int]
) -> Optional[datetime]:
    """When the leader next completes `lap_number` (any lap, if unknown) after `after`."""
    return min(
        (event.at for event in lap_events
         if event.at > after and (lap_number is None or event.lap_number >= lap_number)),
        default=None,
    )
