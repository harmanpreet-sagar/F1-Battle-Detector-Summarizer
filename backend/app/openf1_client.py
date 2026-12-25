"""
OpenF1 API client with retry logic and error handling.
"""
from typing import Any, Callable, Dict, List, Optional
import asyncio
import logging

import httpx

from app.config import config

logger = logging.getLogger(__name__)


class OpenF1APIError(Exception):
    """OpenF1 could not be reached, or refused the request."""


def _latest_by_driver(rows: List[Dict]) -> List[Dict]:
    """
    Keep one row per driver_number: the newest `date`, whatever order they
    came in. On a tie the first stays, which replay's cursor matches.
    """
    latest: Dict[int, Dict] = {}
    for row in rows:
        driver_num = row.get("driver_number")
        if driver_num is None:
            continue
        current = latest.get(driver_num)
        if current is None or (row.get("date") or "") > (current.get("date") or ""):
            latest[driver_num] = row
    return list(latest.values())


# A Retry-After longer than this is not worth honouring in-process: ingest
# would sit silent for minutes, and a live poll that late is useless anyway.
MAX_RETRY_AFTER_S = 120.0


class OpenF1Client:
    """Client for interacting with the OpenF1 API."""

    def __init__(self, sleep: Callable = asyncio.sleep):
        self.base_url = config.OPENF1_BASE_URL
        self.timeout = config.OPENF1_TIMEOUT_S
        self.max_retries = config.OPENF1_MAX_RETRIES
        self.retry_base_s = config.OPENF1_RETRY_BASE_S
        self._sleep = sleep
        # OpenF1 publishes no free-tier rate limit, so identify ourselves
        # rather than arriving as an anonymous default-UA client.
        headers = {"User-Agent": config.OPENF1_USER_AGENT}
        # Live data needs OpenF1's paid Sponsor tier. Historical data is free
        # and unauthenticated, so the header is simply absent without a token.
        if config.OPENF1_API_TOKEN:
            headers["Authorization"] = f"Bearer {config.OPENF1_API_TOKEN}"
        self._headers = headers
        self._client: Optional[httpx.AsyncClient] = None

    @property
    def client(self) -> httpx.AsyncClient:
        """
        The HTTP client, built on first use.

        Building it loads a TLS context, ~0.3s on a cold serverless instance,
        and replay never makes a request at all.
        """
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self.timeout,
                headers=self._headers,
                verify=config.OPENF1_CA_BUNDLE or True,
            )
        return self._client

    @client.setter
    def client(self, value: httpx.AsyncClient) -> None:
        self._client = value

    async def get_endpoint(self, endpoint: str, params: Optional[Dict[str, Any]] = None) -> List[Dict]:
        """Fetch any OpenF1 endpoint by name, retrying with backoff."""
        url = f"{self.base_url}/{endpoint}"

        for attempt in range(self.max_retries):
            last_attempt = attempt == self.max_retries - 1
            try:
                logger.debug(f"Requesting {url} (attempt {attempt + 1}/{self.max_retries})")
                response = await self.client.get(url, params=params or {})
                response.raise_for_status()
                return response.json()

            except httpx.HTTPStatusError as e:
                status = e.response.status_code
                logger.warning(f"HTTP error {status}: {e}")
                # A 4xx says the request itself is wrong, so repeating it
                # cannot help. 429 is the exception: it means "not yet".
                if (400 <= status < 500 and status != 429) or last_attempt:
                    raise OpenF1APIError(f"HTTP {status}") from e
                delay = self._retry_delay(attempt, e.response)

            except Exception as e:  # no connection, a timeout, or a body that is not JSON
                logger.warning(f"Request error: {e}")
                if last_attempt:
                    raise OpenF1APIError(f"Request failed: {e}") from e
                delay = self._retry_delay(attempt)

            await self._sleep(delay)

        return []  # only when OPENF1_MAX_RETRIES is 0

    def _retry_delay(self, attempt: int, response: Optional[httpx.Response] = None) -> float:
        """
        How long to wait before the next attempt: doubling from retry_base_s,
        or what a 429's Retry-After asks for.
        """
        if response is not None and response.status_code == 429:
            retry_after = response.headers.get("Retry-After", "")
            try:
                return min(MAX_RETRY_AFTER_S, max(0.0, float(retry_after)))
            except ValueError:
                pass  # absent, or an HTTP date; fall back to doubling
        return self.retry_base_s * (2 ** attempt)

    # -- what live polling needs -------------------------------------------

    async def get_latest_session(self) -> Optional[Dict]:
        """Get the most recent session."""
        sessions = await self.get_endpoint("sessions")
        return sessions[-1] if sessions else None

    async def get_drivers(self, session_key: int) -> List[Dict]:
        """Get driver information for a session."""
        return await self.get_endpoint("drivers", {"session_key": session_key})

    async def get_latest_positions(self, session_key: int) -> List[Dict]:
        """Each driver's most recent position row. It carries no gaps."""
        return _latest_by_driver(await self.get_endpoint("position", {"session_key": session_key}))

    async def get_latest_intervals(self, session_key: int) -> List[Dict]:
        """
        Each driver's most recent gap row (`interval`, `gap_to_leader`).

        /intervals refreshes roughly every 4s, so several polls return the same
        row. Callers use its `date` to tell a fresh sample from a repeat.
        """
        return _latest_by_driver(await self.get_endpoint("intervals", {"session_key": session_key}))

    async def get_latest_laps(self, session_key: int, count: int = 3) -> Dict[int, List[Dict]]:
        """
        Each driver's last `count` completed laps, oldest first.

        A row without a `lap_duration` is the lap in progress and is skipped.
        """
        by_driver: Dict[int, List[Dict]] = {}
        for row in await self.get_endpoint("laps", {"session_key": session_key}):
            driver_num = row.get("driver_number")
            if driver_num is None or row.get("lap_duration") is None:
                continue
            by_driver.setdefault(driver_num, []).append(row)

        return {
            driver_num: sorted(laps, key=lambda r: r.get("lap_number") or 0)[-count:]
            for driver_num, laps in by_driver.items()
        }

    async def close(self):
        """Close the HTTP client, if one was ever built."""
        if self._client is not None:
            await self._client.aclose()


# Global client instance
openf1_client = OpenF1Client()
