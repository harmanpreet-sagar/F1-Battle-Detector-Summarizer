"""
The stability filter: hides a battle until it has persisted.
"""
from dataclasses import dataclass
from datetime import datetime
from typing import Dict

from app.config import config
from app.models import Battle


@dataclass
class Sighting:
    """What the filter remembers about one battle between polls."""
    last_seen: datetime
    last_gap_sample: datetime
    distinct_samples: int = 1


class StabilityFilter:
    """
    Counts how many distinct gap readings each battle has survived.

    Readings, not polls: /intervals refreshes slower than the poll loop, so
    counting polls would let a battle mature on one reading served three times.
    """

    def __init__(self):
        self._sightings: Dict[str, Sighting] = {}

    def __len__(self) -> int:
        return len(self._sightings)

    def admit(self, battle: Battle, gap_sample: datetime, now: datetime) -> bool:
        """
        Record a sighting and say whether the battle has lasted long enough to
        show. Also sets the battle's duration_updates.
        """
        sighting = self._sightings.get(battle.battle_id)
        if sighting is None:
            # Never shown on first sight, whatever the configured minimum.
            self._sightings[battle.battle_id] = Sighting(now, gap_sample)
            battle.duration_updates = 1
            return False

        if gap_sample != sighting.last_gap_sample:
            sighting.distinct_samples += 1
            sighting.last_gap_sample = gap_sample
        sighting.last_seen = now
        battle.duration_updates = sighting.distinct_samples
        return sighting.distinct_samples >= config.BATTLE_MIN_DURATION_UPDATES

    def evict(self, now: datetime) -> None:
        """Forget battles not seen recently, however long they had been running."""
        cutoff = now.timestamp() - config.BATTLE_EVICTION_S
        self._sightings = {
            battle_id: sighting
            for battle_id, sighting in self._sightings.items()
            if sighting.last_seen.timestamp() > cutoff
        }

    def clear(self) -> None:
        self._sightings.clear()
