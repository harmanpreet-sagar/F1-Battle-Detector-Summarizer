"""
A cached race, played back on the broadcast schedule.

This feeds the one long-running pipeline of a container. It follows the same
wall-clock schedule as the stateless path (app/replay/broadcast.py), so both
show the same moment of the same race.

Each pass asks the broadcast where it should be, hands over every tick up to
there, and sleeps one tick's worth of wall time. That is one tick per pass in
steady state and several across a compressed stoppage. On startup or a new race
it is a seek: the pipeline is reset and the race run from lights out to now,
a couple of seconds of work for a full race.
"""
from typing import AsyncIterator, Callable, Optional
import asyncio
import logging

from app.clock import Clock, utcnow
from app.health import health_manager
from app.pipeline import TickData
from app.replay.broadcast import Broadcast, get_broadcast

logger = logging.getLogger(__name__)

# Ticks handed over between yields to the event loop during a seek, so a
# fast-forward through a whole race does not stall request handling.
_SEEK_YIELD_EVERY = 200


class ReplaySource:
    """Ticks of the broadcast's current race, paced to the wall."""

    name = "replay"

    def __init__(
        self,
        clock: Clock,
        broadcast: Optional[Broadcast] = None,
        health=None,
        sleep: Callable = asyncio.sleep,
        wall: Callable = utcnow,
    ):
        self.clock = clock
        self._broadcast = broadcast
        self._health = health or health_manager
        self._sleep = sleep
        self._wall = wall

    @property
    def broadcast(self) -> Broadcast:
        if self._broadcast is None:
            self._broadcast = get_broadcast()
        return self._broadcast

    async def ticks(self) -> AsyncIterator[TickData]:
        run = None
        cursor = None
        next_tick = 0

        while True:
            position = self.broadcast.locate(self._wall())
            replay = self.broadcast.replay(position.index)

            if position.run != run:
                if run is not None:
                    logger.info(f"Replay moving on to session {position.session_key}")
                run = position.run
                cursor = replay.cursor()
                next_tick = 0

            served = 0
            for tick in range(next_tick, position.tick + 1):
                self.clock.set(replay.tick_time(tick))
                yield cursor.tick(tick, reset=(tick == 0))
                served += 1
                if served % _SEEK_YIELD_EVERY == 0:
                    await self._sleep(0)
            next_tick = max(next_tick, position.tick + 1)

            if served:
                self._health.record_successful_position_poll()
                self._health.active_session = True

            await self._sleep(replay.tick_s / self.broadcast.speed)
