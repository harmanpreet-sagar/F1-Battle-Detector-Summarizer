"""
`manifest.json`: what is cached for one race, and what the schedule needs of it.

Each endpoint's row count and content hash are recorded, which is what lets a
repeated ingest recognise unchanged data and write nothing.
"""
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Dict, List, Optional, Tuple
import hashlib
import json

from app.state import parse_openf1_timestamp

# Bumped whenever the stored shape changes in a way a reader must notice.
# Readers refuse a newer version rather than silently misreading it.
SCHEMA_VERSION = 1


def content_hash(rows: List[Dict]) -> str:
    """
    A stable digest of one endpoint's rows.

    Taken over the parsed rows, not the compressed bytes, so it does not
    depend on how they were compressed.
    """
    payload = json.dumps(rows, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _isoformat(moment: Optional[datetime]) -> Optional[str]:
    return moment.isoformat() if moment else None


@dataclass
class EndpointRecord:
    """What the manifest remembers about one fetched endpoint."""
    rows: int
    bytes: int              # compressed size on disk
    hash: str
    missing: bool = False   # endpoint is absent for this session

    @classmethod
    def from_json(cls, data: Dict) -> "EndpointRecord":
        return cls(
            rows=data.get("rows", 0),
            bytes=data.get("bytes", 0),
            hash=data.get("hash", ""),
            missing=data.get("missing", False),
        )


@dataclass
class PlaybackSummary:
    """
    When a race starts, when it ends and where its feed goes quiet (red flags).

    Ingest stores it so a cold instance can lay out the whole playlist from
    manifests and index only the race on air. It depends on two settings,
    kept alongside so a reader can tell when it no longer applies.
    """
    start: datetime
    end: datetime
    quiet_periods: List[Tuple[datetime, datetime]]
    quiet_gap_s: float
    retirement_laps: int

    def applies(self, quiet_gap_s: float, retirement_laps: int) -> bool:
        return self.quiet_gap_s == quiet_gap_s and self.retirement_laps == retirement_laps

    def to_json(self) -> Dict:
        return {
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "quiet_periods": [[a.isoformat(), b.isoformat()] for a, b in self.quiet_periods],
            "quiet_gap_s": self.quiet_gap_s,
            "retirement_laps": self.retirement_laps,
        }

    @classmethod
    def from_json(cls, data: Dict) -> "PlaybackSummary":
        return cls(
            start=parse_openf1_timestamp(data["start"]),
            end=parse_openf1_timestamp(data["end"]),
            quiet_periods=[
                (parse_openf1_timestamp(a), parse_openf1_timestamp(b))
                for a, b in data.get("quiet_periods", [])
            ],
            quiet_gap_s=float(data["quiet_gap_s"]),
            retirement_laps=int(data["retirement_laps"]),
        )


@dataclass
class Manifest:
    """The identity and provenance of one cached session."""
    session_key: int
    year: Optional[int] = None
    round: Optional[int] = None
    circuit: Optional[str] = None
    meeting_name: Optional[str] = None
    session_name: Optional[str] = None
    date_start: Optional[datetime] = None
    date_end: Optional[datetime] = None
    gmt_offset: str = "+00:00"
    fetched_at: Optional[datetime] = None
    schema_version: int = SCHEMA_VERSION
    endpoints: Dict[str, EndpointRecord] = field(default_factory=dict)
    playback: Optional[PlaybackSummary] = None

    @property
    def total_bytes(self) -> int:
        return sum(record.bytes for record in self.endpoints.values())

    @property
    def total_rows(self) -> int:
        return sum(record.rows for record in self.endpoints.values())

    def matches(self, fetched: Dict[str, List[Dict]]) -> bool:
        """True when freshly fetched rows are exactly what is already stored."""
        return all(
            name in self.endpoints and self.endpoints[name].hash == content_hash(rows)
            for name, rows in fetched.items()
        )

    def to_json(self) -> Dict:
        data = {
            "schema_version": self.schema_version,
            "session_key": self.session_key,
            "year": self.year,
            "round": self.round,
            "circuit": self.circuit,
            "meeting_name": self.meeting_name,
            "session_name": self.session_name,
            "date_start": _isoformat(self.date_start),
            "date_end": _isoformat(self.date_end),
            "gmt_offset": self.gmt_offset,
            "fetched_at": _isoformat(self.fetched_at),
            "endpoints": {name: asdict(record) for name, record in self.endpoints.items()},
        }
        if self.playback:
            data["playback"] = self.playback.to_json()
        return data

    @classmethod
    def from_json(cls, data: Dict) -> "Manifest":
        version = data.get("schema_version", 0)
        if version > SCHEMA_VERSION:
            raise ValueError(
                f"cached session {data.get('session_key')} was written by schema "
                f"v{version}; this build reads up to v{SCHEMA_VERSION}"
            )
        playback = data.get("playback")
        return cls(
            session_key=data["session_key"],
            year=data.get("year"),
            round=data.get("round"),
            circuit=data.get("circuit"),
            meeting_name=data.get("meeting_name"),
            session_name=data.get("session_name"),
            date_start=parse_openf1_timestamp(data.get("date_start")),
            date_end=parse_openf1_timestamp(data.get("date_end")),
            gmt_offset=data.get("gmt_offset", "+00:00"),
            fetched_at=parse_openf1_timestamp(data.get("fetched_at")),
            schema_version=version,
            endpoints={
                name: EndpointRecord.from_json(record)
                for name, record in (data.get("endpoints") or {}).items()
            },
            playback=PlaybackSummary.from_json(playback) if playback else None,
        )
