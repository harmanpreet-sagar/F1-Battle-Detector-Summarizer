"""Stand-ins shared by the source and replay tests."""
from datetime import timedelta


class StubHealth:
    """Counts what a source reports, in place of the global health manager."""

    def __init__(self):
        self.positions = 0
        self.laps = 0
        self.errors = 0
        self.active_session = False

    def record_successful_position_poll(self):
        self.positions += 1

    def record_successful_lap_poll(self):
        self.laps += 1

    def record_error(self):
        self.errors += 1


class FakeWall:
    """A wall clock the test sets, with a `sleep` that moves it on."""

    def __init__(self, now):
        self.now = now
        self.slept = []

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += timedelta(seconds=seconds)


async def no_wait(seconds):
    """A sleep that returns at once."""


async def first_ticks(source, count):
    """Take the first `count` ticks, then stop. Sources run forever."""
    out = []
    ticks = source.ticks()
    try:
        for _ in range(count):
            out.append(await ticks.__anext__())
    finally:
        await ticks.aclose()
    return out
