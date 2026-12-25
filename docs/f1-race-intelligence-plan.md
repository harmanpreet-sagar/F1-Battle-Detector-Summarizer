# F1 Battle Detector → Race Battle Intelligence

**Build plan: race replay, post-race battle reports, overtake prediction**

Repo: [`harmanpreet-sagar/F1-Battle-Detector-Summarizer`](https://github.com/harmanpreet-sagar/F1-Battle-Detector-Summarizer) · Baseline: `main` @ `90bc745` (Sep 8, 2026) · Plan written Sep 10, 2026

---

## Contents

1. [Why the pivot](#1-why-the-pivot)
2. [Decisions already made](#2-decisions-already-made)
3. [What we're building](#3-what-were-building)
4. [Where the code is today](#4-where-the-code-is-today)
5. [Phase 0: Foundations](#phase-0--foundations)
6. [Phase 1: Race Replay](#phase-1--race-replay)
7. [Phase 2: Post-race Battle Reports](#phase-2--post-race-battle-reports)
8. [Phase 3: Overtake Prediction](#phase-3--overtake-prediction)
9. [Cross-cutting work](#9-cross-cutting-work)
10. [Publishing the demo](#10-publishing-the-demo)
11. [Timeline](#11-timeline)
12. [Risks and mitigations](#12-risks-and-mitigations)
13. [Open questions](#13-open-questions)
14. [Reference: OpenF1 endpoints we use](#14-reference-openf1-endpoints-we-use)

---

## 1. Why the pivot

| Fact | Consequence |
| --- | --- |
| OpenF1 **live** data needs the paid Sponsor tier (€9.90/month). Data counts as live "from 30 minutes before a session starts until 30 minutes after it ends." | The project as originally designed can't run publicly for free. |
| OpenF1 **historical** data is free, needs no key, and covers every session since 2023. | Every race since 2023 is available, and each new race becomes free about 30 minutes after it ends. |
| Races only run for a few hours on race weekends. | A live-only demo shows nothing most of the time someone opens it. Live mode was a weak demo even before the paywall. |
| A live system has no ground truth. | You can't measure whether it flagged the *right* battles. Historical data tells you how every battle ended, so the project becomes measurable. |

**New positioning:** a race-analysis system that replays any race since 2023 through the detection engine, publishes a battle report after every Grand Prix, and predicts which battles will end in an overtake. It's measured on real outcomes.

**Not doing:** paid live data (the live code path stays, behind a flag); the unofficial F1 SignalR feed (needs F1 account auth, undocumented, not something to run a public app on); a mock-data-only demo.

---

## 2. Decisions already made

| Question | Decision |
| --- | --- |
| When to publish | **As soon as Phase 1 (replay) works.** Deploy to Vercel, then keep the live app updated as Phases 2–3 land — every push to `main` redeploys. |
| Where it's hosted | **Vercel, free Hobby plan, two projects from this one repo** — `backend/` as Python functions, `frontend/` as the Next.js app. That's the arrangement `docs/DEPLOY-VERCEL.md` already sets up for the mock demo, so Phase 1 extends a deployment that works rather than starting one. The consequence that shapes the design: a serverless function is frozen the moment it responds, so there is no long-running poll loop and no state between requests. The broadcast replay is rebuilt per request (1.4). |
| Report text | **Template first, LLM later.** Deterministic, testable text now; LLM narrative as an optional layer with the template as fallback. |
| Where reports go | **In the web app** (a Reports page) **and as Markdown in the repo** (one file per race, committed automatically). |
| Budget | $0. Vercel Hobby (free, non-commercial) plan, OpenF1 free tier, GitHub Actions free minutes. |

---

## 3. What we're building

### 3.1 Three features on one engine

| Feature | What a user sees | What it proves technically |
| --- | --- | --- |
| **Race Replay** | Pick a race (or land on the one playing now), watch battles appear and resolve at 1–20x speed, lap counter, safety car banner. | The detector works on real data. The same pipeline serves live and replay. Time is injected, not read from the wall clock. |
| **Post-race Battle Reports** | After every 2026 Grand Prix: top battles of the race, how each ended, gap charts, race-level stats. | Batch processing, event segmentation, outcome labelling, scheduled automation. |
| **Overtake Prediction** | "Pass chance in the next 3 laps: 38%" on battle cards; "biggest upset" in reports. | Dataset building, leakage-safe splits, baselines, calibration, model serving behind a flag. |

### 3.2 Core principle: one pipeline, many sources

The detector doesn't care where data comes from. Every mode feeds the same `RacePipeline`:

```mermaid
flowchart LR
    subgraph Sources
        L[LiveSource<br/>OpenF1 polling<br/>needs sponsor token]
        R[ReplaySource<br/>cached race files]
        M[MockSource<br/>TEST_MODE]
    end
    L --> P
    R --> P
    M --> P
    C[Clock<br/>wall or race time] --> P
    P[RacePipeline<br/>StateManager + BattleDetector] --> API[FastAPI<br/>/api/battles, /api/replay]
    P --> LOG[Battle log<br/>per tick]
    LOG --> EP[Episodes + outcomes]
    EP --> REP[Reports<br/>JSON + Markdown]
    EP --> ML[Features + labels]
    ML --> MOD[Pass-probability model]
    MOD --> P
```

### 3.3 Data flow, end to end

1. **Ingest:** fetch one race's endpoints from OpenF1 once, store compressed on disk.
2. **Timeline:** merge the endpoints into a single time-ordered event stream.
3. **Replay:** step a race-time clock and hand the pipeline exactly what live polling would have returned at that moment.
4. **Batch analyze:** run the same replay with no sleeping, log every detection.
5. **Episodes:** stitch per-tick detections into battles with a start, an end and an outcome.
6. **Reports:** rank episodes, render JSON and Markdown.
7. **ML:** turn episodes into per-lap samples, train, evaluate, serve.

---

## 4. Where the code is today

**Working:** FastAPI backend (~1,700 lines of Python), Next.js 14 client-only dashboard, **62 backend tests passing**, CI on push/PR, Docker builds. Detection score = `0.5·gap + 0.3·closing + 0.2·pace`, thresholds WATCH 0.55 / HOT 0.70. All P0–P3 items from the earlier review are fixed.

**Blocks replay** (found by reading the code; each has a task below):

| # | Problem | Where | Why it breaks replay |
| --- | --- | --- | --- |
| B1 | Data confidence is computed as *row age vs `datetime.now()`* | `state.py:115-116`, `state.py:132` | A 2025 row is ~a year old, so every driver is `low` confidence. That sets `data_quality_warning`, multiplies every score by 0.7 and flags every battle. |
| B2 | Detector timekeeping uses `datetime.now()` | `battle.py:207`, `battle.py:226` | `first_seen`, `last_seen` and the 30s eviction run on wall time. At 10x speed an unseen battle survives 300 race-seconds instead of 30; in fast batch mode (thousands of ticks in a few wall-seconds) nothing is ever evicted. |
| B3 | Pipeline lives inside `main.py` poll loops with module-level singletons | `main.py`: `run_detection()`, `poll_positions()`, `poll_session_status()` | Can't run a replay, a batch analysis and the API side by side. They'd share one `state_manager` and `battle_detector`. |
| B4 | `track_status` is never set | `session.py:57` | `under_yellow` never fires. Under a safety car the whole field bunches to ~1s gaps, which will show up as a wave of fake HOT battles. |
| B5 | Tyres and pit stops are placeholders | `state.py:147-149` (`tire_compound=None`, `pit_stops_count=0`); pit detection is a ">10s gap jump" heuristic | Reports and ML need real compounds, tyre age and pit laps. `/stints` and `/pit` provide them. |
| B6 | `get_latest_laps()` returns "last N laps as of the request" | `openf1_client.py` | Replay needs "laps completed *as of race time t*", i.e. `date_start + lap_duration ≤ t`. |
| B7 | `current_lap` / `total_laps` are always `None` | `session.py:55-56` | The UI can't show "Lap 34/57", and reports can't say "laps 12–19". |

---

## Phase 0 — Foundations

> **Goal:** make time and data source injectable without changing behaviour. No new features.
> **Where:** GitHub (normal workflow). **Rough size:** 4–8 focused hours.

### 0.1 Clock abstraction (fixes B1, B2)

- Add `app/clock.py`:
  - `Clock` protocol with `now() -> datetime` (always timezone-aware UTC).
  - `WallClock`: real time.
  - `ReplayClock`: holds race time, advanced by the replay source; `set(t)`, `advance(dt)`.
- Pass `now` explicitly instead of calling `datetime.now()`:
  - `StateManager.update_from_openf1_positions(..., now: datetime)` for confidence and gap staleness.
  - `BattleDetector.detect(..., now: datetime)` for `first_seen`, `last_seen`, eviction and `detected_at`.
- `health.py` keeps wall time. Health is about the server, not the race.
- Make all internal datetimes timezone-aware UTC. `battle.py`, `session.py` and `mock_data.py` use naive `datetime.now()`, while OpenF1 timestamps are timezone-aware. Once race time is injected, comparing the two raises `TypeError`.

**Tests:**

- An eviction test driven by a fake clock: a battle unseen for 31 race-seconds is evicted regardless of wall time.
- A row timestamped 2025 with `now` = the same 2025 instant gets `high` confidence.

### 0.2 Extract `RacePipeline` (fixes B3)

- New `app/pipeline.py`:

```python
class RacePipeline:
    def __init__(self, clock: Clock, session: SessionContext): ...
    def ingest(self, tick: TickData) -> None      # positions, intervals, laps, race control, stints
    def detect(self) -> list[Battle]              # runs detection at clock.now()
    def reset(self) -> None
    # read-only views used by the API
    def current_states(self) -> list[DriverState]
    def latest_battles(self) -> list[Battle]
```

- `TickData` is a plain dataclass holding exactly what one live poll returns today (latest position row per driver, latest interval row per driver, recent laps, plus the new track status and stints).
- `main.py` keeps a registry of named pipelines (`"live"`, `"replay"`) in `app.state` instead of module globals. Endpoints read from the active one.
- Keep the old globals as thin aliases for one PR if that makes the diff reviewable, then delete them.

### 0.3 `DataSource` interface

```python
class DataSource(Protocol):
    clock: Clock
    session: SessionContext
    async def ticks(self) -> AsyncIterator[TickData]
```

- `LiveSource`: today's polling code from `poll_positions()` / `poll_session_status()` moved as-is. It accepts an optional `OPENF1_API_TOKEN`, so live mode still works for anyone with a sponsor subscription.
- `MockSource`: today's `TEST_MODE` generator.
- `ReplaySource`: built in Phase 1.
- One runner loop: `async for tick in source.ticks(): pipeline.ingest(tick); pipeline.detect()`.

### 0.4 Config

- `DATA_MODE = live | replay | mock`, defaulting to `mock` so CI stays network-free. Keep `TEST_MODE=true` as a deprecated alias for `mock`.
- `.env.example` and README updated.

**Acceptance for Phase 0:**

- [ ] All 62 existing tests pass unchanged (or with `now` threaded through fixtures).
- [ ] No `datetime.now()` left in `state.py` or `battle.py`.
- [ ] `DATA_MODE=mock` behaves exactly like `TEST_MODE=true` did.
- [ ] New clock tests pass.

---

## Phase 1 — Race Replay

> **Goal:** a public `vercel.app` URL showing a real race replaying through the detector.
> **Where:** GitHub for all of it; Vercel preview deployments are where 1.4 and 1.7 are actually proved (see 1.9). **Rough size:** 15–25 focused hours.
> **Exit:** the demo is live and linked from the README.

### 1.1 Race ingest and cache

Command: `python -m app.ingest --year 2025 --round 14` or `--session-key <key>`

**Fetch** (per race session, one request per endpoint, sequential):

| Endpoint | Used for |
| --- | --- |
| `sessions` | session metadata, `date_start`/`date_end`, circuit |
| `drivers` | names, teams, acronyms (and team colours if present) |
| `position` | running order over time |
| `intervals` | `interval` (gap to car ahead) and `gap_to_leader`, about every 4s |
| `laps` | lap times, sector times, `st_speed`, `is_pit_out_lap` |
| `race_control` | safety car, VSC, flags, red flags (track status, fixes B4) |
| `stints` | compound, `lap_start`/`lap_end`, `tyre_age_at_start` (fixes B5) |
| `pit` | pit laps and `lane_duration` (fixes B5) |
| `overtakes` | official-ish pass list (race only, "may be incomplete"), used in Phase 2 |
| `session_result` | final classification, DNF/DNS/DSQ, used in Phase 2 |
| `starting_grid` | grid order for the lap-1 baseline |

**Don't fetch** `car_data` or `location` (~3.7 Hz telemetry: large, not needed yet).

**Storage:** `data/sessions/{session_key}/{endpoint}.json.gz` plus a `manifest.json` containing `session_key`, `year`, `round`, `circuit`, `fetched_at`, row count per endpoint, a content hash per endpoint and `schema_version`.

**Rules:**

- Refuse to fetch a session whose `date_end` is less than **45 minutes** ago. The live window ends at +30 min; the extra 15 is a buffer. This keeps us inside the free tier by construction.
- Sequential requests, a short pause between them, retry with exponential backoff, a descriptive `User-Agent`. OpenF1 doesn't document free-tier rate limits, so be polite and fetch each race **once**.
- Idempotent: if the manifest exists and its hashes match, skip.

**Measured** — 2025 Hungarian GP (round 14, `session_key` 9928), a 70-lap, 96-minute race with 20 starters:

| Endpoint | Rows | Compressed |
| --- | ---: | ---: |
| `intervals` | 27,144 | 315 KB |
| `laps` | 1,369 | 41 KB |
| `position` | 482 | 3 KB |
| `overtakes` | 232 | 2 KB |
| `race_control` | 95 | 2 KB |
| `stints` | 49 | 0.5 KB |
| `pit` | 29 | 0.7 KB |
| `drivers` | 20 | 1.5 KB |
| `session_result` | 20 | 0.4 KB |
| `starting_grid` | — | absent (404) |
| **Total** | **29,440** | **391 KB** |

`intervals` is 92% of the bytes, at the low end of the 30–40k estimate. **A curated playlist of 5–8 races costs roughly 2–3 MB**, against the < 50 MB target in 1.7 — so bundle size is not the constraint it was expected to be, and there is no reason to trim stored fields or shorten the playlist.

Two things the first real run settled:

- `starting_grid` 404s for this session, which is why the optional endpoints are recorded as absent rather than failing the ingest. A 404 is also not retried: repeating it cannot change the answer, it just costs OpenF1 two more requests.
- `position` carries only 482 rows, because it emits on change rather than on a cadence. Running order comes from there; gaps come from `intervals`.

Building the full timeline from this cache takes **~150 ms** for 29,053 events, which sets the floor for the seek budget in 1.3.

### 1.2 Timeline builder

`app/replay/timeline.py` merges the cached endpoints into one time-ordered stream:

| Event | Timestamp used |
| --- | --- |
| `PositionEvent` | `position.date` |
| `IntervalEvent` | `intervals.date` |
| `LapCompletedEvent` | `laps.date_start + lap_duration` (fixes B6). A lap only exists for the pipeline once it's finished. |
| `RaceControlEvent` → track status change | `race_control.date`, mapped: SafetyCar deployed → `sc`, VSC deployed → `vsc`, red flag → `red`, "track clear"/green → `green`, sector/double yellow → `yellow` |
| `StintEvent` | start of `lap_start` (from that lap's `date_start`) |
| `PitEvent` | `pit.date` |

**Edge cases to handle, each with a test:**

- Laps with a null `lap_duration` (in-progress, pit laps, some lap 1s): no `LapCompletedEvent`.
- Laps with a null `date_start`: fall back to the previous lap's end, else skip.
- `interval` / `gap_to_leader` as `"+1 LAP"` strings: already parsed to `None` by `parse_gap()`. Keep that.
- Pre-race rows (formation lap, grid): the replay starts at the first `LapCompletedEvent` of lap 1 minus lap 1's duration, or at `session.date_start`, whichever is later.
- **Red flags:** long periods with no events. Replay compresses any gap above 60 race-seconds to 5 seconds of playback and shows a "Red flag" banner.
- **Retirements:** a driver whose rows stop. Mark them retired after `session_result.dnf` or after 2 laps with no position/interval rows, and drop them from the running order so they don't create phantom battles.
- Timestamps: always timezone-aware UTC.

### 1.3 `ReplaySource` and `ReplayClock`

- **Tick size = the live poll interval (1.5 race-seconds).** Each tick hands the pipeline the *latest row per driver as of race time t*, which is exactly what `get_latest_positions()` / `get_latest_intervals()` would have returned if polled live at t. Same tick size means the stability filter (`BATTLE_MIN_DURATION_UPDATES`) and eviction behave the same as live.
- **Speed:** `REPLAY_SPEED` of 1, 5, 10 or 20. On the container path the runner sleeps `1.5 / speed` between ticks; on the deployed path nothing sleeps — the speed only decides where the clock points, and the ticks are replayed as fast as they read (1.4).
- **Fast mode** (speed = ∞, no sleeping) is used by seek and by the Phase 2 batch analyzer.
- **Seek:** to jump to race time T, reset the pipeline and run fast mode from the race start to T. Twenty drivers and a few thousand ticks should take well under a second. **Measure it.** If it's slow, checkpoint pipeline state every 5 laps.
- **Playlist:** `REPLAY_PLAYLIST=9xxx,9yyy,...` (session keys). Loops forever.

**The "live-equivalence" test.** This is the strongest engineering claim in the project, so test it directly:

- Take a trimmed real race excerpt (fixture, ~10 laps).
- Path A: serve the rows through a fake HTTP layer to `LiveSource`, advancing a fake clock as if polling live.
- Path B: run the same rows through `ReplaySource`.
- Assert that the battles detected at every tick are identical.

**Built** — `app/replay/engine.py` (the tick grid and a forward-only cursor), `app/sources/replay.py` (`ReplaySource`), `tests/test_live_equivalence.py`. The excerpt is the first 8 laps of the 2025 Hungarian GP (48 KB, `tests/fixtures/race_excerpt/`, regenerated by `python -m tests.fixtures.make_race_excerpt`); it has a pit stop and plenty of position changes but no safety car, because that race had none.

- **Live-equivalence holds at every tick** of the excerpt, 498 of them, with Path A going through the real `OpenF1Client` over a fake HTTP transport. Replaying laps one refresh early (every tick instead of every 7th) makes it fail, so the test has teeth.
- **Laps follow live's cadence.** `LiveSource` reuses its cached `/laps` for `POLL_LAPS_INTERVAL_S`, so replay refreshes laps on the same ticks (every 7th at 1.5s) rather than knowing a lap time up to 10s before live could. `LiveSource` now times that refresh with its own clock, which is the wall when live.
- **Seek, measured:** a full race from lights out is 3,863 ticks in **~1.6s** (0.41 ms/tick). No checkpointing needed. The container path seeks this way on startup and at every new race.
- **The grid is carried.** `position` emits only on change, so dropping pre-race rows left cars without a position until they first changed place — 26 minutes for the last of them at Hungary. The timeline now keeps each driver's last pre-race position and gap as the starting state.
- **Confidence was measured on the wrong row** (a live bug too). It came from the age of the driver's `position` row, which for a car holding its place is minutes old but not stale. Nearly every car rated `low`, every battle took the 0.7× data-quality penalty, and a full replay of Hungary showed a battle on **2 of 3,863 ticks**. Freshness now comes from the newer of the position and interval rows: **1,636 of 3,863** ticks show a battle, 177 of them HOT.
- Retirements reach the pipeline as `TickData.retired` (the car is dropped from the running order), and a new race as `TickData.reset`. A red flag now counts as neutralised in `battle.py`, alongside yellow, SC and VSC.

### 1.4 Broadcast replay: one shared stream, rebuilt per request

With an unknown number of viewers, **one server-side replay that everyone watches** (like a TV channel) is the right v1:

- Constant work per request regardless of viewers, and no per-viewer state to keep.
- The existing `/battles/top` dashboard works almost unchanged.
- Viewers can't fight over speed or race selection, because there are no public controls in v1.

**Why it has to be stateless:** on Vercel there is no process that keeps the replay running between requests — the function is frozen the moment it responds. `backend/app/demo.py` already solves this for mock mode, and Phase 1 generalises the same trick to replay. Make the schedule a pure function of wall-clock time:

```
playlist_duration = sum(race_durations) / REPLAY_SPEED
offset            = (wall_now - REPLAY_EPOCH) mod playlist_duration
→ (race, race_time) = locate(offset)
```

Each request then locates `(race, race_time)` from the clock, replays the preceding `REPLAY_WINDOW_TICKS` ticks (default 48, as in `demo.py`) of that race into a throwaway `RacePipeline` on a `ReplayClock`, and serves what falls out. Detection, the stability filter, closing rate and eviction all run exactly as they do live — over a window rebuilt a millisecond ago rather than one accumulated over the last minute. Every visitor sees the same moment of the same race, and a cold start is indistinguishable from a warm one.

The window must be at least `BATTLE_GAP_TREND_WINDOW * 3` ticks, or no battle accumulates enough distinct gap samples to be shown at all.

**Cost is per request, not per second.** Mock mode rebuilds 48 ticks in ~20ms; **measure the replay equivalent**, since replay ticks read cached rows instead of generating them. If a rebuild is expensive, serve it with `Cache-Control: s-maxage=<one tick>` so Vercel's edge cache collapses concurrent viewers onto a single rebuild.

The container path (`docker-compose.yml`, `uvicorn`) keeps the long-running loop and accumulates state as it does today. Both paths must produce the same battles — see the equivalence test in 1.8.

**Built** — `app/replay/broadcast.py`. Settings: `REPLAY_PLAYLIST`, `REPLAY_SPEED` (default 5; 1x was too slow to watch), `REPLAY_EPOCH`, `REPLAY_WINDOW_TICKS` (48), `REPLAY_QUIET_PLAYBACK_S` (5). `ReplaySource` follows the same schedule on the container path, so a container and a function show the same moment.

- **A bare window is not enough.** Rebuilding only the last 48 ticks diverged from a continuous run: early in the window driver histories are short, pace delta reads the whole history, and the stability filter kept a battle the continuous run had already evicted. The rebuild now ingests `HISTORY_MAX_LEN` (60) ticks of history first without detecting, then detects the last 48.
- **Stateless equivalence, measured** on the full Hungarian GP: the rebuild matches a pipeline that ran from lights out at **all 773 ticks sampled** (every 5th). The only difference is `duration_updates`, which counts within the window and so can only come out lower.
- **Cost:** **37–49 ms** per rebuild (108 ingests, 48 detections), against ~20 ms for mock. Building the broadcast reads and indexes each race once per instance (~150 ms per race), so a cold start with an 8-race playlist pays ~1.2s. If that shows up on a preview deployment, store each race's duration in its manifest at ingest time.
- **Not yet done**, and needed before the deployed demo can run replay: `backend/vercel.json` still pins `DATA_MODE=mock`, and `backend/.vercelignore` excludes `data/`, so the races would not ship in the function (1.7). The `Cache-Control` header waits for a measurement on a real deployment.

### 1.5 API changes

- Prefix every API route with **`/api`** (e.g. `/api/battles/top`, `/api/health`). On Vercel the backend is its own project, so this is about having one API surface that still works when FastAPI serves the frontend at `/` on the container path (1.7). Update `frontend/app/lib/api-client.ts`.
- `GET /api/replay/status` returns `{mode, session_key, meeting_name, circuit, year, race_time, lap, total_laps, track_status, speed, progress_pct, next_race}`.
- `GET /api/replay/sessions` lists cached races from their manifests.
- `GET /api/session/current` gets real `current_lap` / `total_laps` (fixes B7). Current lap = max completed lap of the leader + 1; total laps from `session_result.number_of_laps` of the winner.
- `GET /api/health` adds `mode`, replay position and data manifest version.

**Built** — every route sits on one `APIRouter(prefix="/api")`, including the docs (`/api/docs`, `/api/openapi.json`) and Swagger's OAuth redirect, and a test fails if anything is registered outside `/api`. The frontend client, hooks and the compose healthcheck use the new paths, and `apiClient` has typed `getReplayStatus` / `getReplaySessions` for 1.6.

- `/api/replay/status` also reports `stoppage` (inside a compressed red flag), which the 1.6 banner needs. Outside replay mode, every field but `mode` is null, so the frontend can call it unconditionally.
- `/api/replay/sessions` reads every manifest in the cache and marks which races are `in_playlist`.
- `/api/health` gains `mode` and, in replay, `{session_key, race_time, progress_pct, races, schema_version, manifest_schema_version}`.
- B7 is fixed for replay and mock. Live still has no lap count: `session_result` only exists after the race, and live state carries no lap numbers. That's fine while live sits behind the paid tier.
- **Meeting names come from `/meetings`.** OpenF1's `sessions` rows carry no meeting name, so 9928 was first cached with `null`, and the API fell back to "2025 Hungaroring". Ingest now makes one `/meetings` request per race when the session row lacks the name, and prefers the short `meeting_name` ("Hungarian Grand Prix") over the sponsor's official title. Re-running ingest on a cached race with no name fills it into the manifest without re-fetching any data, which is how 9928 got its name.
- **Deploy both halves together.** The old unprefixed paths are gone, so a frontend built before this change can't talk to a backend built after it. Both Vercel projects deploy from the same push, which keeps the mismatch to the minute between their builds.

### 1.6 Frontend

- **Header:** `REPLAY · 2025 <Grand Prix> · Lap 34/57 · 10x`, a race-time clock and a progress bar.
- **Honesty badge:** "Replay of real race data (OpenF1)". Never imply it's live.
- **Track status banner:** SC / VSC / red flag, with battles greyed out while it's active.
- **Era-aware wording:** the explanation text says "Within DRS range" for any gap < 1.0s (`battle.py`). That's right for 2023–2025 but wrong for 2026, which has no DRS. Use "Within 1s (Overtake Mode range)" for 2026 sessions.
- **Battle cards:** driver acronyms, team names (colours if `/drivers` provides them), gap sparkline (existing `Sparkline.tsx`), explanation text (existing), and tyre compound and age from stints.
- **"Up next"** strip showing the next race in the playlist.
- **Footer disclaimer:** "Unofficial. Not associated with Formula 1. Data: OpenF1."

**Built** — `ReplayHeader`, `TrackStatusBanner`, `UpNext` and `Footer` components, a `useReplayStatus` hook, and richer `BattleCard`s. Checked by screenshot against the backend in replay mode: "REPLAY · 2025 Hungarian Grand Prix · Lap 44/70 · 1x", a race clock, a progress bar, and cards reading "P15 GAS (Alpine, M 10 laps) → P14 BEA (Haas, H 12 laps) · Within DRS range".

- **The top banner never says LIVE over a replay.** It compares data age against the wall clock, which is meaningless for a 2025 race, so in replay it reads "REPLAY · RECORDED RACE" and switches to "RECONNECTING" only when a request fails.
- **The race clock** extrapolates between 2s polls at the broadcast's speed, so it ticks smoothly, and it holds during a compressed stoppage. `/api/replay/status` gained `elapsed_s` for it.
- **Tyres come from replay only.** The cursor tracks each driver's current stint and pit count, `TickData` carries them, and `StateManager` works out tyre age as the age when fitted plus laps run on it. Live polling fetches neither endpoint, so live cards show no tyre.
- **Team colours and acronyms** come from `/drivers` via new `DriverState.name_acronym` / `team_colour` fields. `/api/battles/top` adds `{side}_acronym`, `{side}_team_colour` and `{side}_tyre` for both cars.
- **Era-aware wording** is decided in the backend: `TickData.season` reaches the detector, giving "Within DRS range" before 2026 and "Within 1s (Overtake Mode range)" from 2026 or when the season is unknown. Live gets the season from the session's `year`, which the live-equivalence test caught: without it, live and replay worded the same battle differently.
- **Greyed battles** are rarely visible in practice, because the score is halved under SC/VSC/red and no battle clears the WATCH threshold. The banner is what viewers will actually see.
- Noticed, not fixed: `trend_timestamps` on a battle repeat the position-row time rather than each gap sample's, so they are often identical. The sparkline ignores them, but Phase 2 shouldn't rely on them. This belongs to 1.11.

### 1.7 Deployment packaging for Vercel

Two projects from this one repo, as `docs/DEPLOY-VERCEL.md` describes: `backend/` (FastAPI behind `backend/api/index.py`, routed by `backend/vercel.json`) and `frontend/` (Next.js). Vercel's Next builder wants the Next app at the project root and bundles Python functions from the project root too, so one project can't hold both.

| Change | Detail |
| --- | --- |
| Replay data | Commit a **curated set of 5–8 races** (compressed) under `data/sessions/` so the app never depends on OpenF1 at runtime. It ships *inside* the backend function, so the serverless bundle limit (250 MB uncompressed on Hobby at the time of writing — check it) is the hard ceiling, and Python dependencies count against it. Target **< 50 MB** of race data; if 1.1 says that's tight, trim stored fields or cut the playlist. |
| Cold starts | A cold function pays import time plus one rebuild. Keep module import cheap: load a race's cached rows lazily and memoise them per instance, so a warm instance answers later requests from memory. |
| Function duration | A rebuild must fit comfortably inside the Hobby execution limit. The bounded window (1.4) is what keeps it there — never seek from the race start on a request path. |
| Frontend env | `NEXT_PUBLIC_API_BASE_URL` is inlined at build time, so it must be set for **production and preview** before the build. |
| CORS | Lives in `backend/vercel.json`. The existing `*.vercel.app` origin regex is what makes preview deployments work without re-listing hostnames. |
| Container path | `next.config.js` keeps `output: 'export'` available, and FastAPI mounts `frontend/out` at `/` after registering `/api` routes, so the Docker image stays a single same-origin app. Compose sets `DATA_MODE`; the dev server proxies `/api` to the backend. |
| Push-to-deploy | Both projects import this repo with different Root Directories, so `main` redeploys on push and every PR gets a preview URL. |

**Built** — `backend/vercel.json` runs `DATA_MODE=replay` and ships `data/sessions/**` via `includeFiles`. A root `Dockerfile` builds one same-origin image (Next static export served by FastAPI at `/` through `FRONTEND_DIR`, mounted after `/api`), and `docker-compose.yml` is a single service. The per-service Dockerfiles are gone. `npm run dev` proxies `/api` to `:8000`, so the API base URL defaults to empty (same origin) everywhere except Vercel. The deployment log is in `docs/DEPLOY-VERCEL.md`.

- **The playlist was chosen by measurement.** I ingested ten 2025 candidates, fast-replayed each, and ranked them by time with a battle in the points plus time at HOT. The six kept: São Paulo (28.9% / 7.8%), Britain, Austria, Bahrain, Belgium and Hungary. Australia and Miami were dropped (about 10% and 4% of the race with a battle in the points). That's 2.2 MB, against the < 50 MB target.
- **Two bugs found while choosing.**
  - **No retry backoff.** OpenF1 rate-limited a 1-request-per-second ingest (HTTP 429), and the client turned out to retry with no delay at all, despite 1.1's "retry with exponential backoff". It now doubles from `OPENF1_RETRY_BASE_S` and honours `Retry-After`, capped at 120s.
  - **Steward notices read as safety cars.** Notices that merely mention the safety car ("... NOTED - SAFETY CAR INFRINGEMENT") counted as deployments, which froze Bahrain under a safety car for its last 27 minutes and Britain for 79% of the race. Only race control's `SafetyCar` category deploys one now, and a test fails if any shipped race is neutralised for over half its length.
- **Measured locally:**
  - **Cold start** is ~1.2s to import (mostly FastAPI; building the OpenF1 client is now deferred, saving ~0.3s) plus ~1.1s on the first request, which indexes all six races.
  - **A warm request** is ~30ms.
  - **The bundle** is ~25 MB (deps ~20 MB) against the 250 MB limit.
  - If the cold start matters on a preview deployment, the fix is to store each race's start, end and stoppages in its manifest at ingest and build a race's timeline only when the broadcast reaches it.
- **The Docker image is built and verified** (264 MB). `/` serves the dashboard, `/api/docs` and `/api/health` answer from the same port, an unknown path returns 404, and the container indexes all six races in ~1.3s at startup before joining the broadcast. Its quiet periods are all after the chequered flag, where the feed thins out during the cool-down lap. A race ends with the last timing data from a car, 1-4 minutes after the flag.
- **Verified on Vercel** in 1.9, on the PR #14 preview.

### 1.8 Tests (network-free, CI stays green on race weekends)

- `tests/fixtures/race_excerpt/`: ~10 laps of one real race, all endpoints, trimmed and committed. It must include at least one pit stop, one position swap and, ideally, a VSC or SC period.
- Timeline: ordering, lap-completion timestamps, null handling, red-flag compression, retirement.
- Replay: the tick at t equals latest-row-per-driver ≤ t; seek(T) state equals play-to-T state.
- Track status: **no HOT or WATCH battles while `sc`/`vsc` is active**, and battles recover after the restart.
- Live-equivalence test (1.3).
- Schedule: `locate(offset)` wraps correctly across playlist boundaries.
- **Stateless equivalence:** a pipeline rebuilt from the last `REPLAY_WINDOW_TICKS` ticks at race time t reports the same battles as one that has run continuously from the race start to t — the replay sibling of `tests/test_demo.py`. Where it can't match exactly (a battle older than the window), assert the difference is bounded and write down what it is.
- API: `/api/replay/status` shape; on the container path, static files served at `/` with `/api/*` still winning over static.

**Built** — most of this list was written alongside 1.1–1.7, so 1.8 was an audit against it, which found three gaps and one bug.

- **Already covered:** timeline ordering, lap completion, nulls, red-flag compression and retirement (`test_timeline.py`); tick = latest row per driver and seek = play (`test_replay.py`); live equivalence; schedule wrapping; stateless equivalence, whose one permitted difference is `duration_updates` (the rebuild counts only gap samples inside its window, so it can only count fewer); the API and container-path tests (`test_api.py`).
- **The excerpt** is 8 laps rather than ~10, with a pit stop and 20+ position changes but no safety car (Hungary had none). The safety car tests write one into it.
- **Gaps closed:**
  - **Every shipped race, every tick, through the detector:** no HOT or WATCH battle while `sc`/`vsc`/`red`, and battles come back after restarts. It takes ~17s, the slowest test in the suite, but it runs on what actually ships.
  - **Stateless equivalence through a safety car:** the rebuild now matches a continuous run across a restart, not only in green running.
  - **The exact playlist boundary:** the boundary instant is the next race's tick 0.
- **Bug found: the Belgian GP's safety car start was shown as racing.** It ran four laps behind the safety car, then had a rolling start, and race control has no `SafetyCar` message for any of it. "RACE WILL START BEHIND THE SAFETY CAR" is filed under `Other`, and the "GREEN LIGHT - PIT EXIT OPEN" that followed read as a track green. The replay showed WATCH and HOT battles in a safety car queue. The fix:
  - Start-behind-the-safety-car messages now deploy it.
  - "STANDING START" releases it.
  - "ROLLING START" releases it when the leader completes that lap.
  - The pit exit light no longer counts as a track status.

  The five other races are unchanged. The test that checks battles under a safety car can't catch a safety car the mapping misses, since those laps read as green, so a separate test pins Belgium's start. Its green comes as lap 5 begins.

### 1.9 Where the platform-shaped work gets proved

All the work happens in GitHub with the normal PR workflow — there's no second workspace. What varies is *where you find out whether something works*.

| Work | Proved | Why |
| --- | --- | --- |
| 1.1–1.3 ingest, timeline, replay engine; 1.5 API; 1.6 frontend; 1.8 tests | Locally + CI | Pure logic. Nothing about it is platform-specific, and the local test loop is faster. |
| 1.4 stateless broadcast | By test locally, **then on a preview deployment** | The equivalence test proves the rebuild matches a continuous run. Only a deployment shows the real per-request cost and cold-start behaviour. |
| 1.7 bundle size, cold starts, function duration | **Preview deployment** | Bundle limits, import time and execution limits are properties of the platform, and guessing at them locally is the slow way round. |
| Env vars, CORS, the production URL | **Vercel project settings** | It's the deploy target. |

- Deploy the mock demo first — it already works (`docs/DEPLOY-VERCEL.md`) — so the two projects, env vars and CORS are settled before replay data starts growing the bundle.
- Open the replay PR early enough that its preview deployment surfaces packaging problems while there's still time to design around them, rather than at the end.
- Keep `docs/DEPLOY-VERCEL.md` current as the deployment log: what broke (bundle size, cold starts, build, env vars), how each was solved. Future-you will need it the next time the free tier shifts.
- Take 3–4 screenshots and a 30–60s screen recording (GIF or video) of the replay. These go in the README and keep the project presentable wherever the link is read (see §10).

**Verified on the PR #14 preview:**

- **The backend preview serves the replay** at `/api/*`, with `mode: replay` and all six races indexed.
- **The frontend preview reads from it across origins**, so the CORS regex holds.
- **Warm requests take ~150 ms from Toronto**, almost all of it network and routing. A trivial route through the same function costs about the same as the per-request rebuild.
- **One request in the first eight landed on a new instance**, at ~1.8 s.
- **Responses now carry `Server-Timing`**, so the server-side cost can be read off a deployment instead of inferred.
- **Three things went wrong in deployment, all settings, none in the code:**
  - The backend preview was behind Vercel Authentication.
  - The frontend's `NEXT_PUBLIC_API_BASE_URL` pointed at the wrong deployment.
  - The production backend still serves `main`'s pre-`/api` code until the PR merges.

**Still to do:**

- **Read the cold start off `Server-Timing`** on a fresh deployment, whose first request is cold by construction.
- **Take more screenshots and the screen recording.** One desktop screenshot is in the README, taken from the local frontend against the preview backend: the frontend preview is behind Vercel's login, and headless Chrome can't render below 504px, so a phone shot needs a real device.
- **Check the production URL in a private window after the merge**, and again once the function has gone cold.

### 1.10 Minimum shippable cut (if time runs short before publishing)

Must ship: 0.1–0.3, 1.1, 1.2, 1.3 (without seek optimisation), 1.4 with a **single race looping**, track status from race control, 1.5 prefix + status endpoint, 1.6 header + badge + SC banner, 1.7.

Can slip until after publishing: playlist of multiple races (one race looping is fine — but the per-request rebuild itself can't slip, since nothing shows without it), tyre info on cards, "up next", live-equivalence test (write it right after).

**Acceptance for Phase 1:**

- [ ] Public `vercel.app` URL shows a real race replay with battles on screen on first load, cold function included.
- [ ] No battles shown during SC/VSC periods in the chosen race(s).
- [ ] Lap counter and race name correct; honesty badge and disclaimer visible.
- [ ] CI green; new tests added; `DATA_MODE=mock` still works.
- [ ] README has a demo link, screenshots/GIF and a "How replay works" section.
- [ ] Demo link verified in a private browser window, and again after the function has gone cold.
- [ ] Clean-up pass (1.11) done before Phase 2 starts.

### 1.11 Clean-up pass

Phase 0 and 1 were built as a series of fixes, each one reasoned in place, and the code shows it: more branching, more comments and more moving parts than "replay a cached race through a detector" needs. Before Phase 2 builds on it, take one pass whose only goal is to make it simpler. It doesn't block publishing the demo, but it does block Phase 2.

**Rules:**

- Behaviour-preserving only. No new features, and no detection changes hiding inside a refactor.
- The equivalence tests are the safety net: live-equivalence (1.3), stateless-vs-continuous (1.4) and the mock demo tests must stay green without being loosened. If a simplification needs a test changed, that test was pinning implementation rather than behaviour, so say so in the PR.
- Measure the result: lines of code in `app/` before and after, and the per-request rebuild time, which must not regress.

**Candidates, from building 1.1–1.4:**

| Where | What's convoluted | Direction |
| --- | --- | --- |
| `main.py` | `DATA_MODE` and `DEMO_STATELESS` are checked in five separate places (`current_pipeline`, `lifespan`, `poll_session_status`, `/session/current`, `/health`). | One mode object chosen at startup that answers "give me the pipeline" and "give me the session". Handlers stop branching. |
| `demo.py` vs `replay/broadcast.py` | Two implementations of the same idea, a schedule that's a pure function of the wall clock plus a per-request window rebuild, each with its own window setting (`DEMO_WINDOW_TICKS`, `REPLAY_WINDOW_TICKS`). | Make mock one more source the broadcast can play, or extract the shared rebuild, so there's one stateless path. |
| `TickData.states` | Mock produces finished `DriverState`s, so the pipeline has a second door just for it. | Have the mock generator emit OpenF1-shaped rows like every other source. |
| Track status | Live reads `session.track_status` (never set); replay derives it from race control. | One source of truth: the race-control mapping, fed by whichever source is running. |
| Module singletons | `state_manager` and `battle_detector` are no longer used by anything; `session_manager`, `openf1_client`, `mock_data_generator` and `health_manager` are imported globally where they could be passed in. | Delete the dead ones; inject the rest where tests currently monkeypatch. |
| `battle.py` | `_detect` is one long function covering pairing, scoring, intensity, explanation text and tracking; the flag `under_yellow` now also means SC, VSC and red. | Split scoring, wording and stability filtering; rename the flag to `neutralised`. |
| `state.py` | `update_from_openf1_positions` mixes parsing, gap carry-forward and confidence; tyre and pit fields are always `None`/`0`. | Small functions; fill the tyre fields from stints (1.6) or drop them. |
| `config.py` | ~45 settings on one class, some only read by tests. | Group by concern; delete what nothing reads. |
| `replay/engine.py` | `ReplayCursor` reads `RaceReplay._times` directly. | Give the replay an `events_between` accessor. |
| Tests | `StubHealth` / `_NoHealth`, `first_ticks` / `take` and fake clocks are redefined across files. | Move the shared fakes to `conftest.py` or one helpers module. |
| Comments | Many docstrings retell the bug that motivated them at length. | Keep the *why* in a sentence; the story belongs in the commit message and this plan. |

The list is a starting point, not a mandate. Do the items that make the code shorter and clearer, and drop any that turn out to just move complexity around.

**Built** — `app/` went from 5,010 lines to 3,994, with API output identical to before at 240 instants across all six races.

- **One mode object.** `modes.py` is chosen at startup (stateless replay, continuous replay or live), so no request handler checks `DATA_MODE`. `main.py` only assembles the app; the endpoints are in `routes.py`.
- **Mock mode is gone**, rather than sharing the broadcast's path. Six real races ship with the repo and need no network either, so replay is the default and what CI runs. `TEST_MODE`, `DEMO_WINDOW_TICKS` and `TickData.states` went with it. Mentions of mock elsewhere in this plan are history.
- **Two unused routes are gone:** `/api/drivers/{n}/trend` and `/api/replay/sessions` (1.5).
- **Long modules are split:** `battle.py` into detection, `scoring.py` and `stability.py`; the replay's `timeline.py` and `store.py` into events, track status, timeline, manifest and store.
- **Not done:** `under_yellow` keeps its name, because it is in the API. Live mode still reads no track status, because that would be a feature, not a clean-up.

---

## Phase 2 — Post-race Battle Reports

> **Goal:** after every 2026 Grand Prix, a ranked battle report appears in the app and in the repo with no manual step. The 2023–2025 back catalogue is filled in too.
> **Where:** GitHub + GitHub Actions. **Rough size:** 20–30 focused hours.

### 2.1 Batch analyzer

> **Built 25 Dec 2026** in `app/analyze.py`. What differs from the plan below:
>
> - **The log also holds the full running order**, retired cars, pit stop counts and tyres at every tick. Without the order, a pass that happens once the gap is over `BATTLE_MAX_GAP_S` can't be seen.
> - **It stays in memory.** A race takes about 6 s to analyze, so nothing is written unless `--save` is given, which writes `data/derived/{session_key}/battle_log.json.gz` (gitignored).
> - **The laps table is deferred to Phase 3**, its main user. It can be rebuilt from the raw cache.
> - **Raw and penalised scores are both logged.** Gaps refresh about every 4 s but confidence drops to medium after 3 s, so 41–60% of close-pair readings take the ×0.7 data-quality penalty on normal data. Judge that in 2.8 before changing it, because a fix changes the live demo.

Command: `python -m app.analyze --session-key <key>`

- Runs `ReplaySource` in fast mode through a fresh `RacePipeline`.
- To avoid hiding battles the stability filter hasn't matured yet, it logs **every candidate pair with score and intensity at every tick**, not just shown battles. It writes `data/derived/{session_key}/battle_log.jsonl.gz`, one line per tick: race time, lap, track status, and all candidate pairs with gap, closing rate, pace delta, score, intensity and flags.
- Also writes `laps_table.parquet` or `.csv.gz` (per driver per lap: position at lap end, lap time, sectors, `st_speed`, compound, tyre age, pit in/out, track status during lap). Phase 3 builds features from this.

### 2.2 Battle episodes

> **Mapped 25 Dec 2026, not built yet.** This is the build map for 2.2 and 2.3 together (step "2B"). Where it differs from the text below, the map wins. The counts come from a throwaway prototype on the six cached races, so treat them as rough.
>
> **Rules**
>
> | Question | Rule |
> | --- | --- |
> | When are two cars battling? | Adjacent and within 2.0 s, allowing breaks of up to 1 lap |
> | Which battles are kept? | Those that reach WATCH or HOT and last at least 1 lap, **or** include a lasting pass |
> | What is a pass? | The new order holds for 2 laps, or until a pit stop or the finish, and a pit stop didn't cause it |
> | Outcome | `PASS`, `PASS_AND_REPASS` or `HELD` |
> | End reason, stored separately | Gap opened, third car, pit stop, retirement, safety car or race end. This replaces the `ENDED_BY_*` outcomes, which overlapped with `PASS` |
> | Safety cars | Pause the battle; that time doesn't count towards its length |
> | Lap 1 | Passes don't count, because it's a reshuffle. A fight that carries on into lap 2 is kept |
> | Swap-backs | A new order that lasts at least 10 s but less than 2 laps is recorded separately, not as a pass, so ranking (2.4) can reward it |
>
> **What the prototype showed**
>
> - **`/pit` timestamps come late.** About 87% of the places lost around a stop come before its `date`, so they would look like on-track passes. Use the entry time instead: `date` minus the time spent in the lane.
> - **The gap limit barely matters.** 1.5, 2.0 and 2.5 s gave 548, 570 and 577 battles in total, about 95 a race. Ranking picks the best, so don't tighten the rules yet.
> - **About 230 lead changes didn't last 2 laps.** Some are data flicker and some are real, hence the swap-back rule.
> - **A third car getting between the two is the most common ending**, about a third of battles.
>
> **Build order**
>
> 1. Add pit entry and exit times to the `app.analyze` log.
> 2. `app/reports/episodes.py`: find the battles.
> 3. `app/reports/outcomes.py`: label them, and compare passes with `/overtakes`.
> 4. A `--battles` option on `app.analyze` that prints a race's battles.
> 5. Tests for each rule on small made-up races, plus the real excerpt.
>
> **Done when** every rule has a test, all six races run, the match rate with `/overtakes` is measured, and about 20 battles (a mix of passes, holds and swap-backs) have been checked by hand against race highlights. The hand check matters because `/overtakes` nearly copies the position data, so the two agreeing doesn't prove a label is right.

A battle as a human understands it spans many ticks, and **the drivers swap roles when the pass happens**. The detector's `battle_id` (`{chaser}_{ahead}`) flips at exactly the moment we care about most.

**Segmentation rules** (`app/reports/episodes.py`):

- Episode key = the **unordered** driver pair `{a, b}`.
- Start: first tick the pair reaches WATCH or HOT.
- Continue while the pair is adjacent and gap ≤ `EPISODE_MAX_GAP_S` (default 2.0s), allowing breaks of up to `EPISODE_MERGE_S` (default 1 lap) for interval-feed noise.
- **Role swap inside an episode is allowed.** That's the pass.
- End when: the gap exceeds the max for more than the merge window, either car pits, either car retires, a car between them splits the pair for more than 1 lap, or the race ends.
- SC/VSC periods **pause** an episode rather than ending it. Pre-SC and post-restart fighting between the same pair is one story, but SC time doesn't count toward duration.
- Discard episodes shorter than `EPISODE_MIN_LAPS` (default 1 lap) unless they end in a pass.

**Episode record:**

```jsonc
{
  "episode_id": "2025-14-4-81-1",
  "drivers": [4, 81], "attacker_start": 81, "defender_start": 4,
  "start": {"t": "...", "lap": 12}, "end": {"t": "...", "lap": 19},
  "laps": 7.4, "sc_laps_excluded": 0,
  "positions_at_stake": [5, 6],
  "gap": {"min": 0.31, "mean": 0.74, "series": [[t, gap], ...]},   // downsampled to ~1 point per 4s
  "peak_score": 0.81, "time_hot_s": 96, "time_watch_s": 312,
  "max_closing_rate": -0.031, "pace_delta_mean": -0.42,
  "within_1s_laps": 5,
  "tyres": {"attacker": {"compound": "MEDIUM", "age_start": 4}, "defender": {"compound": "HARD", "age_start": 17}},
  "outcome": "PASS", "outcome_lap": 18, "label_source": "both",
  "end_reason": "gap_opened"
}
```

### 2.3 Outcome labelling

| Outcome | Rule |
| --- | --- |
| `PASS` | The attacker is ahead at episode end (from `position`) and stayed ahead for ≥ 2 laps, and the swap wasn't caused by a pit stop. |
| `PASS_AND_REPASS` | The order swapped and then swapped back inside the episode. |
| `HELD` | The defender was still ahead when the episode ended on gap/race end. |
| `ENDED_BY_PIT` | The episode ended because either car pitted (`/pit`). |
| `ENDED_BY_SC` | An SC/VSC neutralised it and the fight didn't resume. |
| `ENDED_BY_DNF` | Either car retired. |

**Pass evidence is cross-checked from two sources:**

- `overtakes` rows between the two drivers inside the episode window (OpenF1 says this endpoint "may be incomplete").
- `position` order changes between the two drivers, **excluding** swaps where either car was in the pit lane that lap, and swaps involving a lapped car.
- `label_source` = `overtakes` | `position` | `both`. **Report the agreement rate** between the two sources per season. That's a label-quality number to quote, and the input for deciding which source Phase 3 trusts.

### 2.4 Ranking: "battles of the race"

`battle_rank_score` is a documented formula with weights in config and every term unit-tested:

| Term | Intuition | Default weight |
| --- | --- | --- |
| Duration (laps, capped at 15) | Long fights are better stories | 0.25 |
| Closeness (share of time within 1.0s) | Close means real threat | 0.25 |
| Peak intensity (max detector score) | Uses the existing engine | 0.15 |
| Outcome drama: `PASS_AND_REPASS` > `PASS` > `HELD` > `ENDED_BY_*` | Something happened | 0.20 |
| Stakes: podium (P1–P3) > points boundary (P10/P11) > points > rest | Matters to the result | 0.15 |

Tune the weights once by eye on 3–4 races you watched, then **freeze them** and commit the reasoning. They must not be retuned per race.

### 2.5 Report content (template-based)

**Per race** (`reports/{year}/{round:02d}-{slug}.json` + `.md`):

1. **Header:** Grand Prix name, circuit, date, winner, number of laps, SC/VSC/red flag periods.
2. **Race at a glance:** episodes detected, passes detected vs rows in `/overtakes`, longest battle, closest battle (lowest mean gap over ≥ 3 laps), most-defended driver (most `HELD` outcomes).
3. **Top 5 battles.** Each has:
   - Title: `VER vs NOR · P2 · Laps 31–44`
   - 2–3 generated sentences, e.g. *"NOR closed from 1.4s to 0.3s over four laps on tyres 11 laps fresher, then passed on lap 41. VER re-passed a lap later but lost the place for good on lap 43."*
   - Gap-over-time chart (web: Recharts, already a dependency; Markdown: a small PNG rendered by matplotlib in the Action, or a sparkline table if PNGs bloat the repo).
   - Outcome badge.
4. **All other episodes:** a compact table.
5. **Method note:** a link to how detection, episodes and outcomes work, and known limitations.

**Template rules:**

- Every sentence is assembled from episode fields. There's no free text, so there's nothing to hallucinate.
- A small phrase bank per situation (closing, holding, undercut, tyre offset, SC restart) with deterministic selection (hash of episode id), so reports don't all read the same while staying reproducible.
- Snapshot tests: fixture episode → exact expected sentences.

### 2.6 Outputs

**Markdown in repo:** `reports/2026/15-italian-gp.md`, plus `reports/README.md` as a season index table, regenerated on every run.

**Web app:**

- `reports/index.json` (season → races → headline) and one JSON file per race.
- New pages: **Reports index** (season tabs, race cards with the #1 battle headline) and **Report view** (`/reports/?race=2026-15`).
  - Use a query parameter rather than dynamic routes so `output: 'export'` never needs a rebuild when a report is added.
- **Getting new reports onto the deployed app:** the backend serves `/api/reports/*` by fetching the JSON from the repo's raw GitHub URL (`REPORTS_SOURCE_URL`), cached for 10 minutes, falling back to the copy bundled at deploy time. The Action's commit to `main` triggers a redeploy anyway; the fetch matters because it refreshes running instances without waiting for a build, and keeps a growing pile of reports out of the function bundle.

### 2.7 Automation: GitHub Actions

`.github/workflows/race-reports.yml`:

- **Triggers:** `schedule` every 6 hours, plus `workflow_dispatch` with optional `session_key` / `year` inputs for backfills and re-runs.
- **Steps:**
  1. List 2026 `Race` sessions with `date_end < now − 45 min` that have no report, or whose report is < 48h old (re-run once, since data can fill in after the race).
  2. For each: `ingest → analyze → episodes → report`.
  3. Compare the new manifest hashes with the previous ones and regenerate only if data changed.
  4. Commit with a bot identity (`reports: 2026 R15 Italian GP`) to `main`. Permissions: `contents: write`.
- **Separate from CI.** The existing CI stays network-free. This workflow is the only thing that talks to OpenF1.
- **Raw data** isn't committed for all seasons. Raw caches are uploaded as **Actions artifacts / GitHub Release assets** (`data-2025.tar.gz`). Only derived episodes, laps tables and reports are committed. This keeps the repo small and the deployed backend function under Vercel's bundle size limit.
- **Failure notification:** the workflow fails loudly (red X, email from GitHub) if a race older than 24h still has no report.

**Backfill:** run the dispatch once per season for 2023, 2024, 2025 and 2026-to-date. This produces the historical reports and **the Phase 3 dataset**. Sprint races: include them in the data (flagged `is_sprint`), but reports cover Grands Prix only in v1.

### 2.8 Detector evaluation (the first real metric, and it comes free here)

Once outcomes exist, measure the *existing heuristic* before any ML:

- **Pass coverage:** share of position-confirmed, non-pit passes in 2025 preceded by a WATCH/HOT detection for that pair within the previous 3 laps.
- **HOT precision:** share of HOT episodes that end in `PASS` or `PASS_AND_REPASS`.
- **SC false-positive check:** count of WATCH/HOT ticks during SC/VSC. Should be ~0 after B4.

These numbers go in the README and give Phase 3 its baseline.

### 2.9 LLM narrative (optional, after templates are solid)

- Input: the race's episode JSON and stats only. No raw data, no web.
- Output: a 120–200-word race battle story per report, stored in the report JSON (`narrative` field). It's generated **once** in the Action, never at page load.
- **Fact guard:** extract every driver code, lap number, position and time from the output. If any isn't present in the input facts, discard the narrative and fall back to the template text.
- The API key lives in a GitHub Actions secret. Choose a provider with a usable free tier at the time you build this, since those change often.
- Flag in the UI: "Narrative generated from race data by an LLM, checked against the numbers."

### 2.10 Tests

- Episode segmentation on synthetic gap series: a simple hold; a pass with role swap staying one episode; a pit ending an episode; SC pausing without ending; a car splitting the pair.
- Outcome rules: a pit-induced swap isn't a `PASS`; a lapped-car swap is ignored; a repass is detected.
- Ranking terms; the index regenerates; snapshot tests for the Markdown and JSON of the fixture race.
- A dry-run mode for the workflow script against the fixture (no network), run in CI.

**Acceptance for Phase 2:**

- [ ] The next 2026 Grand Prix after merge gets a report in the repo and on the site with no manual action.
- [ ] Reports exist for all 2025 Grands Prix (and ideally 2023–2024).
- [ ] Label source agreement rate and detector evaluation metrics (2.8) published in the README.
- [ ] Reports page live on the deployed app.

---

## Phase 3 — Overtake Prediction

> **Goal:** replace hand-picked weights with a model that predicts whether a battle ends in a pass, beats the heuristic on held-out races, and is honest about its limits.
> **Where:** GitHub for code; training locally or in Colab — never on the deploy target, since a serverless function is the wrong shape for training. **Rough size:** 30–50 focused hours.

### 3.1 Problem framing

**Question:** *Given an active battle at the end of lap L, will the attacker complete a pass on the defender within the next H laps?*

- **Unit of prediction:** one sample per **(episode, completed lap)**. Per-tick samples would be thousands of near-duplicate rows that inflate the dataset and leak between train and test.
- **Horizon:** `H = 3` laps by default; also report `H = 1` and `H = 5`.
- **Label:** 1 if the attacker is ahead of the defender at the end of any lap in `L+1 … L+H` **and** it wasn't pit-induced (Phase 2 outcome rules), else 0.
- **Which label source:** decide from the Phase 2 agreement rate. Default is position-based passes with the pit/lapped-car exclusions, using `overtakes` as a cross-check feature for label noise analysis, never as an input feature.
- **Framing considered and rejected for v1:** "will this *episode* ever end in a pass?" It's simpler, but it can't update during a battle, which is what the replay UI needs.

### 3.2 Dataset

- Built from the Phase 2 laps tables and episodes for 2023, 2024, 2025 and 2026-to-date, Grands Prix plus sprints (`is_sprint` flag).
- **Measure and report before modelling:** number of races, episodes, samples, positive rate, positives per season. Expect heavy class imbalance, since most battle-laps don't end in a pass.
- Output: `ml/data/samples_{season}.parquet` (derived, small, committed) and a `datasheet.md` (fields, filters, known gaps per season).

### 3.3 Features (all knowable at the end of lap L)

| Group | Features |
| --- | --- |
| Gap dynamics | gap at lap end; mean and min gap over lap L; gap change over last 1 and 3 laps; closing rate (existing function) |
| Pace | lap-time delta last 1 / 3 laps (existing `calculate_pace_delta`); per-sector deltas from `duration_sector_1..3` |
| Straight-line | `st_speed` delta, `i1_speed`/`i2_speed` deltas (speed-trap advantage is a big factor in passing) |
| Tyres | attacker and defender compound; tyre age each; **age delta**; compound offset (softer vs harder); laps into stint |
| Battle history | laps in episode so far; count of "near misses" (gap < 0.5s then reopened) so far; time within 1.0s |
| Race context | race progress (L / total laps); positions at stake (podium / points boundary); laps since last SC/VSC restart; track status during lap L; `is_sprint` |
| Conditions | rainfall / track temperature from `weather` (add in v2 if coverage is good) |
| Circuit | circuit pass-difficulty prior = pass rate per battle-lap at that circuit **computed from training seasons only** |
| Heuristic | the existing detector's peak score during lap L, both as a feature and as a standalone baseline |

**Leakage rules (write them as tests):**

- No feature may read any row timestamped after the end of lap L.
- No `session_result`, no `overtakes`, no final positions.
- Circuit priors are computed inside each training fold only.
- Samples from the same race never appear in both train and test.

### 3.4 Regulation change: 2026 is a different sport for passing

2026 rules replaced DRS with active aero and an **"Overtake Mode"** energy boost available to a car running within about one second of the car ahead. Passing dynamics learned on 2023–2025 may not transfer. This isn't a problem to hide; it's the most interesting finding the project can report.

**Evaluation design:**

| Split | Train | Validate | Test | Answers |
| --- | --- | --- | --- | --- |
| **A: within-era** | 2023–2024 | 2025 first half | 2025 second half | How good is the model under stable rules? |
| **B: cross-era** | 2023–2025 | (reuse A's settings) | 2026 races to date | How much does it degrade under new rules? |
| **C: adapted** | 2023–2025 + 2026 first half, with a `season_2026` indicator (or 2026-only fine-tune) | — | 2026 second half | Does a little new-era data recover the drop? |

- All splits are **temporal by race**. Never random, since consecutive laps of one battle are near-identical.
- Inside training data, use **grouped cross-validation by race** for hyperparameters.
- Confidence intervals by **bootstrapping over races**, not samples.

### 3.5 Baselines and models

**Baselines** (must be beaten to claim anything):

1. **Base rate:** predict the training positive rate for everyone.
2. **Heuristic score:** the existing detector score used as a probability-like ranking, plus "HOT ⇒ pass" as a hard classifier.
3. **Simple rule:** gap < 1.0s **and** attacker faster over last 3 laps.

**Models:**

1. **Logistic regression:** standardised features, class weights, L2. Interpretable coefficients go straight into the README.
2. **Gradient boosting:** scikit-learn `HistGradientBoostingClassifier` (no extra dependency), early stopping on validation.
3. **Calibration:** isotonic or Platt on the validation split. The UI shows percentages, so they have to mean something.

### 3.6 Metrics

| Metric | Why |
| --- | --- |
| **PR-AUC** (primary) | Imbalanced classes. ROC-AUC flatters. |
| ROC-AUC | Comparable with other work |
| Precision at recall 0.5, and precision@k per race (top-k battle-laps flagged) | Maps to "if we highlight 5 battles, how many deliver?" |
| **Brier score + calibration curve** | Probabilities shown to users must be trustworthy |
| Per-circuit and per-season breakdown | Where it fails (street circuits, wet races) |
| Split A vs B vs C comparison | The regulation-change story |

**Headline for the README** (fill in real numbers):
> "On held-out 2025 races, the model reached PR-AUC **X** vs **Y** for the rule-based detector. Under 2026's new overtaking rules, performance dropped to **Z**; adding half a season of 2026 data recovered it to **W**."

### 3.7 Code layout

```
ml/
  build_dataset.py      # laps tables + episodes → samples parquet (deterministic, tested)
  features.py           # pure functions, shared with serving
  splits.py             # temporal and race-grouped splits
  train.py              # baselines + logreg + GBM, writes artifacts and metrics.json
  evaluate.py           # tables, curves, bootstrap CIs → ml/reports/
  model_card.md         # data, splits, metrics, limitations, intended use
  artifacts/
    pass_model_v1.json  # logreg: coefficients + scaler + calibration map (no pickle)
    pass_model_v1.joblib# GBM, only if it wins by a meaningful margin
```

- **`features.py` is imported by both training and the backend**, so training and serving compute features identically. Add a test that asserts identical feature vectors from the training path and the serving path for the fixture race.
- **Serving preference:** if logistic regression is within noise of GBM, ship logistic regression as pure-Python coefficients. That means zero new runtime dependencies, nothing added to the serverless bundle, and no scikit-learn import on every cold start. Only add scikit-learn to the backend if GBM wins clearly.

### 3.8 Integration

- `PASS_MODEL = none | logreg | gbm` (default `none` until the model card is done).
- **Replay:** at each lap completion, active battles get `pass_prob_next_3_laps`. The card shows "Pass chance (3 laps): 38%" with a tooltip explaining what it means and a link to the model card.
- **Reports:** for each top battle, a probability-over-laps mini chart; race-level "**Biggest upset**" (a pass that happened at the lowest predicted probability) and "**Best defence**" (highest cumulative predicted probability that was held).
- **API:** `/api/battles/top` includes `pass_prob` when enabled; `/api/model` returns the version, training data window and headline metrics.

### 3.9 Retraining

- `workflow_dispatch` workflow `retrain.yml`: rebuild dataset → train → evaluate.
- **Promotion gate:** the new model is promoted only if it beats the current one on the *fixed* test split's PR-AUC with no calibration regression (Brier score not worse by more than a set tolerance). Otherwise it saves metrics and exits without swapping.
- Run it manually after every few 2026 races. Don't schedule it; retraining should be a decision.

**Acceptance for Phase 3:**

- [ ] Dataset datasheet and leakage tests committed.
- [ ] Model card with Split A/B/C results, baselines, calibration and bootstrap CIs.
- [ ] Model served behind `PASS_MODEL` in replay and reports.
- [ ] README headline numbers filled in with real results, including where it doesn't work.

---

## 9. Cross-cutting work

### 9.1 Repository layout after all phases

```
F1-Battle-Detector-Summarizer/
├── .github/workflows/
│   ├── ci.yml                 # unchanged: network-free tests, lint, build (+ static export)
│   ├── race-reports.yml       # Phase 2: scheduled ingest → analyze → report → commit
│   └── retrain.yml            # Phase 3: manual retrain with promotion gate
├── backend/vercel.json        # Vercel backend project: routing, env, CORS
├── backend/api/index.py       # Vercel function entry point (ASGI)
├── backend/app/
│   ├── clock.py               # Phase 0
│   ├── pipeline.py            # Phase 0
│   ├── sources/{live,mock,replay}.py
│   ├── replay/{timeline,schedule}.py
│   ├── ingest.py  analyze.py
│   ├── reports/{episodes,outcomes,ranking,templates,render}.py
│   └── (existing) state.py battle.py models.py openf1_client.py session.py health.py config.py
├── frontend/app/
│   ├── page.tsx               # replay dashboard
│   └── reports/page.tsx       # index + ?race= view
├── ml/                        # Phase 3
├── data/
│   ├── sessions/              # curated replay races only (committed, compressed)
│   └── derived/               # episodes + laps tables (committed, small)
├── reports/                   # Phase 2: Markdown + JSON per race, season index
└── docs/
    ├── how-replay-works.md
    ├── how-reports-work.md
    └── DEPLOY-VERCEL.md
```

### 9.2 Config reference (new)

| Variable | Default | Phase |
| --- | --- | --- |
| `DATA_MODE` | `replay` | 0 |
| `OPENF1_API_TOKEN` | unset (live mode needs it) | 0 |
| `REPLAY_PLAYLIST` | curated session keys | 1 |
| `REPLAY_SPEED` | `5` | 1 |
| `REPLAY_EPOCH` | fixed ISO timestamp | 1 |
| `REPLAY_WINDOW_TICKS` | `48` | 1 |
| `DEMO_STATELESS` | `true` on Vercel, `false` for the container path | 1 |
| `EPISODE_MAX_GAP_S` / `EPISODE_MERGE_S` / `EPISODE_MIN_LAPS` | `2.0` / 1 lap / `1` | 2 |
| `REPORTS_SOURCE_URL` | raw GitHub URL of `reports/` | 2 |
| `PASS_MODEL` | `none` | 3 |

### 9.3 Testing and CI principles

- **CI never touches the network.** Everything runs on committed fixtures. Only `race-reports.yml` and `retrain.yml` talk to OpenF1.
- One real, trimmed race excerpt is the shared fixture for replay, episodes, reports and feature parity tests.
- Add `npm run build` with static export to CI so an export-breaking change fails the PR.
- Coverage gate on new modules: aim for ≥ 85% on `replay/`, `reports/` and `ml/features.py`.

### 9.4 Data etiquette and legal hygiene

- Fetch each race once, cache it, sequential requests, backoff. Credit OpenF1 in the README and app footer.
- "Unofficial, not associated with Formula 1 companies" disclaimer. No F1 logos or trademarked graphics; use driver acronyms and team names as plain text only.
- Only use historical data (the 45-minute guard in 1.1). Never scrape the official live timing feed.

### 9.5 Documentation

README rewrite at the end of each phase, in this order: demo link + GIF → what it does (3 features) → headline metrics → architecture diagram (§3.2) → how replay equals live → how reports and outcomes work → model card link → limitations → local setup → project history (the P0–P3 fixes doc is worth linking; it shows debugging).

---

## 10. Publishing the demo

### 10.1 Before sharing the link

- [ ] Production URL works in a private browser window and after the function has gone cold.
- [ ] README top section has the demo link, GIF and a 3-line summary of what the project does.
- [ ] `docs/DEPLOY-VERCEL.md` matches what was actually deployed: projects, root directories, env vars, CORS, replay data.
- [ ] A PR preview URL was checked too, so reviewers get a link that works.
- [ ] The production URL and the GitHub repo link are both recorded somewhere durable.

### 10.2 What the free plan does and doesn't allow

Vercel Hobby has no publish expiry — the URL stays up — but it has its own edges:

- **Non-commercial use only.** A portfolio demo is fine; anything with revenue attached isn't.
- **Execution limits and monthly invocation/bandwidth allowances.** Every open tab polls the broadcast replay, so a burst of visitors is a burst of invocations. Keep the dashboard's poll interval honest and let `Cache-Control: s-maxage` absorb concurrent viewers at the edge (1.4).
- **No persistent process, no writable disk.** Nothing on the request path may assume state survives between requests. Anything that needs to accumulate belongs in a build step, a GitHub Action, or the container path.
- Check the current Hobby limits when you deploy; they change.

### 10.3 Optional: a database for reports

Everything is files today. SQLite isn't an option on the deploy target — the serverless filesystem is ephemeral — so this would mean a hosted Postgres free tier (Vercel Postgres, Neon or similar). Querying episodes and reports from it would remove the raw-GitHub fetch described in 2.6 and make season filtering and cross-race queries cheap. Worth a small task after Phase 2 if time allows; files are fine until the report count makes them awkward.

---

## 11. Timeline

Assumes roughly **20 focused hours/week**. Scale the dates if your availability differs. The dates are proposals, not commitments.

| Window | Work | Milestone |
| --- | --- | --- |
| **Sep 11–12** | Phase 0 (clock, pipeline, sources) | PR merged, CI green |
| **Sep 12–18** | Phase 1: ingest, timeline, replay; stateless schedule, Vercel packaging and publish | Public `vercel.app` URL |
| **~Sep 19** | README, GIF, deploy notes, checklist in §10.1 | **Demo published and shareable** |
| Sep 21 – Oct 4 | Phase 2 (analyzer, episodes, outcomes, reports, Action, backfill) | Reports page live; first automatic 2026 report |
| Oct 5–11 | Detector evaluation (2.8), README metrics, optional database task (§10.3) | First real metrics published |
| Oct 12 – Nov 15 | Phase 3 (dataset, features, splits, models, model card, serving) | Pass probability live behind flag |
| Rest of season | Automatic reports; one or two manual retrains | Season-long track record |

If the Phase 1 date slips, publish the **minimum shippable cut** (§1.10) rather than waiting for the full feature set.

---

## 12. Risks and mitigations

| Risk | Likelihood | Impact | Mitigation |
| --- | --- | --- | --- |
| Committed race data pushes the backend function past Vercel's bundle limit | Medium | Blocks deploy | Measure sizes in 1.1 before choosing the playlist; target < 50 MB; trim stored fields or cut races; bulk raw data stays in Actions artifacts |
| Per-request rebuild too slow, or invocations add up | Medium | Sluggish board, or free-tier limits hit | Bounded window (1.4); measure the rebuild; `s-maxage` edge caching collapses concurrent viewers onto one rebuild |
| Cold start shows nothing | Medium | Bad first impression | Any instance can serve any moment, because the schedule is a pure function of the clock; lazy memoised race loading; loading state that says "Warming up replay…" |
| OpenF1 rate limits (undocumented) or temporary outage | Medium | Ingest fails | Fetch once and cache; backoff; curated races committed so the app never needs OpenF1 at runtime |
| `overtakes` endpoint incomplete | Known | Noisy labels | Cross-check with position changes; publish agreement rate; position-based labels by default |
| Safety car / VSC produces fake battles | High until B4 fixed | Detector looks broken on real data | Race control → track status in Phase 1; explicit test |
| Interval feed gaps or lag | Medium | Jumpy gaps, bad closing rates | Existing gap-sample timestamps + staleness logic; episode merge window |
| 2026 rules break the model | High | Worse 2026 predictions | Planned Split B/C evaluation; report it openly |
| Stateless rebuild disagrees with the continuous run | Medium | Battles differ between Docker and Vercel | Equivalence test (1.8); window ≥ `BATTLE_GAP_TREND_WINDOW × 3`; document the bounded difference |
| Scope creep before publishing | High | Demo never goes live | Hard cut line in §1.10; publish first, polish after |
| Wall-clock bugs hiding elsewhere | Medium | Subtle replay errors | Grep-enforced rule: no `datetime.now()` outside `clock.py`, `health.py` and `sources/mock.py` (add a test that fails on it) |

---

## 13. Open questions

None of these block Phase 0. Answer them as each phase starts.

1. **Replay playlist:** which 5–8 races? Suggest picking them *after* 1.1 measures sizes, favouring races with varied scenarios (SC period, tyre-offset fights, a wet race if data coverage is good).
2. **Prediction horizon:** is 3 laps the right primary horizon for the UI, or is "next lap" more intuitive to show?
3. **Sprints in reports:** data only (current plan), or separate sprint reports too?
4. **LLM provider** for 2.9: pick when you get there, based on free tiers available at that time.
5. **Repo name:** keep `F1-Battle-Detector-Summarizer` (fits well now that Summarizer is real) or rename?
6. **Database task** (§10.3): move episodes and reports into a database after Phase 2, or do flat files stay good enough?

---

## 14. Reference: OpenF1 endpoints we use

| Endpoint | Key fields | Notes |
| --- | --- | --- |
| `sessions` | `session_key`, `session_name`, `session_type`, `date_start`, `date_end`, `circuit_short_name`, `year`, `is_cancelled` | Filter `session_type=Race`; `session_name` distinguishes Sprint |
| `drivers` | `driver_number`, names, `team_name` | Per session |
| `position` | `date`, `driver_number`, `position` | No gap fields (that was the old P0-1 bug) |
| `intervals` | `date`, `driver_number`, `interval`, `gap_to_leader` | Races only; ~every 4s; `"+1 LAP"` strings for lapped cars |
| `laps` | `lap_number`, `date_start`, `lap_duration`, `duration_sector_1..3`, `i1_speed`, `i2_speed`, `st_speed`, `is_pit_out_lap` | Values may not exactly match TV graphics |
| `race_control` | `date`, `category` (Flag, SafetyCar, …), `flag`, `scope`, `sector`, `lap_number`, `message` | Source of track status |
| `stints` | `stint_number`, `lap_start`, `lap_end`, `compound`, `tyre_age_at_start` | Tyres |
| `pit` | `date`, `lap_number`, `lane_duration`, `stop_duration` | `stop_duration` from the 2024 US GP onwards; `pit_duration` deprecated |
| `overtakes` | `date`, `overtaking_driver_number`, `overtaken_driver_number`, `position` | Races only; "may be incomplete" |
| `session_result` | `position`, `number_of_laps`, `dnf`, `dns`, `dsq`, `duration`, `gap_to_leader` | Final classification |
| `starting_grid` | grid positions | Available after official results |
| `weather` | rainfall, temperatures | Every minute; Phase 3 v2 |

**Sources:** [OpenF1 (pricing, live vs historical)](https://openf1.org/) · [OpenF1 API docs](https://openf1.org/docs/) · [Vercel limits (Hobby)](https://vercel.com/docs/limits) · [F1 2026 terms explained (The Race)](https://www.the-race.com/formula-1/boost-overtake-mode-active-aero-recharge-key-2026-terms-explained/) · [FastF1 PR #760 (live timing auth)](https://github.com/theOehrly/Fast-F1/pull/760)
