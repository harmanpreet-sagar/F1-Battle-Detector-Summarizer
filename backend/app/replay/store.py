"""
The on-disk race cache: `data/sessions/{session_key}/{endpoint}.json.gz`, plus
a `manifest.json` per race describing what was fetched.

`app/ingest.py` writes here once per race. Replay reads from here, and the
deployed app ships a handful of these directories in its bundle, so serving a
replay never touches OpenF1.
"""
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional
import gzip
import json
import logging

from app.config import config
from app.replay.manifest import SCHEMA_VERSION, EndpointRecord, Manifest, content_hash

logger = logging.getLogger(__name__)

# What is fetched per race, in this order, and whether the race is unusable
# without it. The optional ones are missing for some sessions, and a 404 on
# one of those must not cost us the whole race.
#
# `car_data` and `location` are deliberately absent: ~3.7 Hz telemetry for 20
# cars is orders of magnitude larger than everything here combined.
ENDPOINTS: Dict[str, bool] = {
    "session_result": False,  # final classification, DNF/DSQ
    "drivers": True,          # names, teams, acronyms
    "position": True,         # running order over time
    "intervals": True,        # gap to car ahead, gap to leader
    "laps": True,             # lap and sector times
    "race_control": True,     # safety car, VSC, flags
    "stints": False,          # compound and tyre age
    "pit": False,             # pit laps and lane duration
    "overtakes": False,       # official-ish pass list (Phase 2)
    "starting_grid": False,   # grid order for the lap-1 baseline (Phase 2)
}


def read_rows(path: Path) -> List[Dict]:
    """Read one gzipped endpoint file. A missing file is an empty endpoint."""
    if not path.exists():
        return []
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        return json.load(handle)


def write_rows(path: Path, rows: List[Dict]) -> int:
    """
    Write one endpoint, compressed. Returns the size on disk.

    gzip normally stamps its header with an mtime and filename. Pinning both
    makes the bytes a function of the rows alone, so re-ingesting an unchanged
    race is not a git diff.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(rows, separators=(",", ":"), default=str).encode("utf-8")
    with open(path, "wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw,
                           compresslevel=9, mtime=0) as handle:
            handle.write(payload)
    return path.stat().st_size


class SessionArchive:
    """
    One cached race, read lazily.

    Rows are decompressed on first access and then kept, because a warm
    serverless instance answers many requests from one loaded race.
    """

    def __init__(self, path: Path, manifest: Manifest):
        self.path = path
        self.manifest = manifest
        self._cache: Dict[str, List[Dict]] = {}

    @property
    def session_key(self) -> int:
        return self.manifest.session_key

    def rows(self, endpoint: str) -> List[Dict]:
        """Rows for one endpoint. An endpoint absent for this race gives []."""
        if endpoint not in self._cache:
            self._cache[endpoint] = read_rows(self.path / f"{endpoint}.json.gz")
        return self._cache[endpoint]


class SessionStore:
    """The `data/sessions/` directory: find, read and write cached races."""

    def __init__(self, root: Optional[Path] = None):
        # A relative path resolves against backend/, so the cache is found no
        # matter which directory the process was started from. (Joining an
        # absolute path discards the backend/ part.)
        backend = Path(__file__).resolve().parents[2]
        self.root = backend / (config.REPLAY_DATA_DIR if root is None else root)

    def path_for(self, session_key: int) -> Path:
        return self.root / str(session_key)

    def manifest_path(self, session_key: int) -> Path:
        return self.path_for(session_key) / "manifest.json"

    def has(self, session_key: int) -> bool:
        return self.manifest_path(session_key).exists()

    def read_manifest(self, session_key: int) -> Optional[Manifest]:
        """The race's manifest, or None if it is not cached or not readable."""
        path = self.manifest_path(session_key)
        if not path.exists():
            return None
        try:
            return Manifest.from_json(json.loads(path.read_text(encoding="utf-8")))
        except (ValueError, KeyError) as exc:
            logger.warning(f"Unreadable manifest at {path}: {exc}")
            return None

    def write_manifest(self, manifest: Manifest) -> None:
        path = self.manifest_path(manifest.session_key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(manifest.to_json(), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

    def save(self, manifest: Manifest, fetched: Dict[str, List[Dict]]) -> Manifest:
        """Write every endpoint plus the manifest that describes them."""
        directory = self.path_for(manifest.session_key)
        for endpoint, rows in fetched.items():
            size = write_rows(directory / f"{endpoint}.json.gz", rows)
            manifest.endpoints[endpoint] = EndpointRecord(
                rows=len(rows),
                bytes=size,
                hash=content_hash(rows),
                missing=not rows and not ENDPOINTS.get(endpoint, True),
            )
        manifest.schema_version = SCHEMA_VERSION
        self.write_manifest(manifest)
        return manifest

    def load(self, session_key: int) -> SessionArchive:
        """Open a cached session for reading."""
        manifest = self.read_manifest(session_key)
        if manifest is None:
            raise FileNotFoundError(
                f"no cached session {session_key} under {self.root}; "
                f"run `python -m app.ingest --session-key {session_key}`"
            )
        return SessionArchive(self.path_for(session_key), manifest)

    def manifests(self) -> List[Manifest]:
        """Every readable cached session, oldest race first."""
        if not self.root.exists():
            return []
        found = [
            self.read_manifest(int(directory.name))
            for directory in self.root.iterdir()
            if directory.is_dir() and directory.name.isdigit()
        ]
        # Undated manifests sort last rather than crashing the comparison.
        far_future = datetime.max.replace(tzinfo=timezone.utc)
        return sorted(
            (manifest for manifest in found if manifest is not None),
            key=lambda m: (m.date_start or far_future, m.session_key),
        )

    def session_keys(self) -> List[int]:
        return [manifest.session_key for manifest in self.manifests()]
