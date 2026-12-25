/**
 * The battle timeline's data: how each poll extends it, how it is stored, and
 * how it is grouped for drawing. No React here; see hooks/useBattleTimeline.
 */
import type { Battle, BattleIntensity, TrackStatus } from '../types/api'
import { isNeutralised } from './track-status'

/** One unbroken spell of a pair fighting. */
export interface TimelineEpisode {
  key: string
  battleId: string
  chaser: string
  ahead: string
  chaserColour: string | null
  aheadColour: string | null
  firstLap: number
  lastLap: number
  peak: Exclude<BattleIntensity, 'NONE'>
}

export interface Timeline {
  sessionKey: number | null
  startLap: number | null
  /** The latest lap recorded, to tell when the replay has started over. */
  lastLap: number | null
  episodes: TimelineEpisode[]
  neutralisedLaps: number[]
}

/** A pair that drops out for more than this many laps starts a new episode. */
const REJOIN_LAPS = 2

export function emptyTimeline(sessionKey: number | null): Timeline {
  return { sessionKey, startLap: null, lastLap: null, episodes: [], neutralisedLaps: [] }
}

/** The timeline after one poll. Returns a new object; `previous` is not changed. */
export function advanceTimeline(
  previous: Timeline,
  lap: number,
  battles: Battle[],
  trackStatus: TrackStatus | null | undefined,
): Timeline {
  // The playlist loops, so the same race can start again from lap 1. A lap
  // behind the latest one seen means a new run: drop the old run's history.
  const looped = previous.lastLap !== null && lap < previous.lastLap
  const timeline = looped ? emptyTimeline(previous.sessionKey) : previous
  const episodes = timeline.episodes.map((e) => ({ ...e }))

  for (const b of battles) {
    if (b.intensity === 'NONE') continue
    const latest = episodes.filter((e) => e.battleId === b.battle_id).pop()

    if (latest && lap - latest.lastLap <= REJOIN_LAPS) {
      latest.lastLap = lap
      if (b.intensity === 'HOT') latest.peak = 'HOT'
    } else {
      episodes.push({
        key: `${b.battle_id}@${lap}`,
        battleId: b.battle_id,
        chaser: b.chaser_acronym || String(b.chaser_driver_number),
        ahead: b.ahead_acronym || String(b.ahead_driver_number),
        chaserColour: b.chaser_team_colour ?? null,
        aheadColour: b.ahead_team_colour ?? null,
        firstLap: lap,
        lastLap: lap,
        peak: b.intensity,
      })
    }
  }

  const newlyNeutralised = isNeutralised(trackStatus) && !timeline.neutralisedLaps.includes(lap)

  return {
    ...timeline,
    startLap: timeline.startLap ?? lap,
    lastLap: lap,
    episodes,
    neutralisedLaps: newlyNeutralised ? [...timeline.neutralisedLaps, lap] : timeline.neutralisedLaps,
  }
}

const STORAGE_PREFIX = 'f1bd.timeline.'

export function loadTimeline(sessionKey: number | null): Timeline {
  if (sessionKey === null) return emptyTimeline(null)
  try {
    const raw = window.sessionStorage.getItem(STORAGE_PREFIX + sessionKey)
    if (raw) {
      const parsed = JSON.parse(raw) as Timeline
      if (parsed.sessionKey === sessionKey && Array.isArray(parsed.episodes)) return parsed
    }
  } catch {
    // Storage blocked or corrupt: start fresh.
  }
  return emptyTimeline(sessionKey)
}

export function saveTimeline(timeline: Timeline) {
  if (timeline.sessionKey === null) return
  try {
    window.sessionStorage.setItem(STORAGE_PREFIX + timeline.sessionKey, JSON.stringify(timeline))
  } catch {
    // Not worth failing the page over.
  }
}

/** Every episode of one pair, drawn as one row. */
export interface PairLane {
  battleId: string
  firstLap: number
  lastLap: number
  /** In lap order, never empty. */
  segments: TimelineEpisode[]
}

/** Group episodes into one lane per pair, ordered by when the pair first fought. */
export function pairLanes(episodes: TimelineEpisode[]): PairLane[] {
  const byPair = new Map<string, PairLane>()
  for (const e of [...episodes].sort((a, b) => a.firstLap - b.firstLap)) {
    const lane = byPair.get(e.battleId)
    if (lane) {
      lane.segments.push(e)
      lane.lastLap = e.lastLap
    } else {
      byPair.set(e.battleId, { battleId: e.battleId, firstLap: e.firstLap, lastLap: e.lastLap, segments: [e] })
    }
  }
  return Array.from(byPair.values()).sort((a, b) => a.firstLap - b.firstLap || a.battleId.localeCompare(b.battleId))
}

/** The `max` most recently active pairs, kept in first-fought order. */
export function mostRecentLanes(lanes: PairLane[], max: number): PairLane[] {
  const keep = new Set(
    [...lanes].sort((a, b) => b.lastLap - a.lastLap || b.firstLap - a.firstLap).slice(0, max).map((l) => l.battleId),
  )
  return lanes.filter((l) => keep.has(l.battleId))
}
