"""Which F1 session is running, for live mode."""
from typing import Optional
import logging

from app.clock import utcnow
from app.health import health_manager
from app.models import SessionStatus
from app.openf1_client import openf1_client

logger = logging.getLogger(__name__)


class SessionManager:
    """Remembers the current session and notices when a new one starts."""

    def __init__(self):
        self.current_session: Optional[SessionStatus] = None
        # Survives current_session going None, so a dropped poll does not read
        # as a new session on the way back.
        self._last_session_key: Optional[int] = None

    def set_session(self, session: Optional[SessionStatus]) -> bool:
        """
        Replace the current session. True if this is a *new* session.

        Losing the session does not count: callers clear their accumulated
        state on a True, and a one-poll gap must not wipe a race in progress.
        """
        self.current_session = session
        if session is None or session.session_key == self._last_session_key:
            return False
        self._last_session_key = session.session_key
        return True

    async def update_current_session(self) -> bool:
        """Poll OpenF1 for the latest session. True if it is a new one."""
        try:
            data = await openf1_client.get_latest_session()
            if not data:
                logger.warning("No active session found")
                return self.set_session(None)

            # OpenF1's session row has no status, lap count or track status, so
            # the first is assumed and the others are left unset.
            session = SessionStatus(
                session_key=data.get("session_key"),
                session_name=data.get("session_name", "Unknown"),
                session_type=data.get("session_type", "Unknown"),
                session_status="started",
                circuit_short_name=data.get("circuit_short_name", "Unknown"),
                meeting_name=data.get("meeting_official_name") or data.get("meeting_name", "Unknown"),
                year=data.get("year"),
                gmt_offset=data.get("gmt_offset", "+00:00"),
                updated_at=utcnow(),
            )
            logger.info(
                f"Session updated: {session.meeting_name} - "
                f"{session.session_name} (key: {session.session_key})"
            )
            return self.set_session(session)

        except Exception as e:
            logger.error(f"Failed to update session: {e}", exc_info=True)
            health_manager.record_error()
            return False

    def get_current_session(self) -> Optional[SessionStatus]:
        return self.current_session

    def is_session_active(self) -> bool:
        return self.current_session is not None
