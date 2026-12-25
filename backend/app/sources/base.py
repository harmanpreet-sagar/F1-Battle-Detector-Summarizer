"""
The interface every tick source shares.

A source pairs ticks with the clock they are timed against. Live hands over
rows as they arrive and reads the wall; replay moves its clock to race time t
and hands over the rows that would have arrived by then. The pipeline cannot
tell the difference (see tests/test_live_equivalence.py).
"""
from typing import AsyncIterator, Protocol, runtime_checkable

from app.clock import Clock
from app.pipeline import TickData


@runtime_checkable
class DataSource(Protocol):
    """One poll of race data at a time, timed by `clock`."""

    clock: Clock
    name: str

    def ticks(self) -> AsyncIterator[TickData]:
        """Yield ticks until cancelled, sleeping between them as needed."""
        ...
