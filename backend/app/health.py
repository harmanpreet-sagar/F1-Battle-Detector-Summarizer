"""
Health of the data feed, as reported by GET /api/health.

Measured in wall time: this is about the server, not the race being shown.
"""
from collections import deque
import time

from app.clock import utcnow
from app.models import HealthStatus


class HealthManager:
    """Remembers recent polls and errors, and sums them up as a status."""

    def __init__(self):
        self.last_successful_poll_positions = None
        self.last_successful_poll_laps = None
        self.error_timestamps = deque(maxlen=100)
        self.openf1_connected = False
        self.active_session = False
        # Set when a source crashed for good, so no more data is coming.
        self.feed_stopped = False

    def record_successful_position_poll(self):
        self.last_successful_poll_positions = utcnow()
        self.openf1_connected = True

    def record_successful_lap_poll(self):
        self.last_successful_poll_laps = utcnow()
        self.openf1_connected = True

    def record_error(self):
        self.error_timestamps.append(time.time())
        self.openf1_connected = False

    def get_error_count_last_minute(self) -> int:
        cutoff = time.time() - 60
        return sum(1 for ts in self.error_timestamps if ts > cutoff)

    def get_data_delay(self) -> float:
        """Seconds since the last successful position poll."""
        if self.last_successful_poll_positions:
            return (utcnow() - self.last_successful_poll_positions).total_seconds()
        return 0.0

    def get_status(self) -> HealthStatus:
        error_count = self.get_error_count_last_minute()
        data_delay = self.get_data_delay()

        if self.feed_stopped:
            status, message = "unhealthy", "The data feed has crashed; see the server log"
        elif not self.openf1_connected:
            status, message = "unhealthy", "Cannot connect to OpenF1 API"
        elif error_count > 10:
            status, message = "degraded", f"High error rate: {error_count} errors/min"
        elif data_delay > 30:
            status, message = "degraded", f"Data is stale: {data_delay:.1f}s old"
        else:
            status, message = "healthy", None

        return HealthStatus(
            status=status,
            openf1_connected=self.openf1_connected,
            last_successful_poll_positions=self.last_successful_poll_positions,
            last_successful_poll_laps=self.last_successful_poll_laps,
            data_delay_seconds=data_delay,
            active_session=self.active_session,
            error_count_last_minute=error_count,
            message=message,
        )


# Shared by the sources, which record into it, and the health endpoint.
health_manager = HealthManager()


def get_health_status() -> dict:
    """The current status as a dict, timestamped."""
    return {**health_manager.get_status().model_dump(), "timestamp": utcnow().isoformat()}
