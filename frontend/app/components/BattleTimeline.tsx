/**
 * Every battle seen so far as a bar across the laps it ran, with neutralised
 * laps shaded and a playhead at the current lap.
 *
 * One row per pair: a pair that fights, drops back and fights again gets
 * several segments on its row, not a new row each time.
 */
'use client'

import { useState } from 'react'
import { teamColour } from '../lib/format'
import { lapPct, lapRuns } from '../lib/laps'
import { mostRecentLanes, pairLanes, type PairLane, type Timeline } from '../lib/timeline'

const LABEL_W = 132
/** Pairs shown before "Show all"; the most recently active win. */
const COLLAPSED_PAIRS = 12

const LEGEND = [
  { label: 'HOT', swatch: 'h-2 w-3.5 rounded-sm bg-f1-red' },
  { label: 'WATCH', swatch: 'h-2 w-3.5 rounded-sm bg-watch' },
  { label: 'Neutralised', swatch: 'h-2 w-3.5 rounded-sm bg-sc/30' },
  { label: 'Now', swatch: 'h-3 w-0.5 bg-white' },
]

function Legend() {
  return (
    <div className="flex flex-wrap gap-4 text-[13px] text-mute">
      {LEGEND.map(({ label, swatch }) => (
        <span key={label} className="flex items-center gap-1.5"><span className={swatch} aria-hidden />{label}</span>
      ))}
    </div>
  )
}

function TeamBar({ colour }: { colour: string | null }) {
  return <span className="h-3 w-[3px] rounded-sm" style={{ backgroundColor: teamColour(colour) }} aria-hidden />
}

function LaneRow({ lane, laps, active }: { lane: PairLane; laps: number; active: boolean }) {
  const first = lane.segments[0]
  const last = lane.segments[lane.segments.length - 1]

  return (
    <li className="flex h-[30px] items-center">
      <span className="flex shrink-0 items-center gap-1.5 font-mono text-[13px] text-mute-soft" style={{ width: LABEL_W }}>
        <TeamBar colour={first.chaserColour} />
        {first.chaser}
        <span className="text-mute">→</span>
        <TeamBar colour={first.aheadColour} />
        {first.ahead}
      </span>
      <div className="relative h-3 flex-1">
        {lane.segments.map((e) => {
          // Only the pair's latest segment can still be running.
          const ongoing = active && e === last
          const label = `${e.chaser} chasing ${e.ahead}, ${e.peak}, laps ${e.firstLap} to ${e.lastLap}${ongoing ? ', ongoing' : ''}`
          const left = lapPct(e.firstLap, laps)
          return (
            <div
              key={e.key}
              className={`absolute inset-y-0 rounded-[3px] ${e.peak === 'HOT' ? 'bg-f1-red' : 'bg-watch'} ${ongoing ? '' : 'opacity-50'}`}
              style={{ left: `${left}%`, width: `max(6px, ${lapPct(e.lastLap + 1, laps) - left}%)` }}
              role="img"
              aria-label={label}
              title={label}
            />
          )
        })}
      </div>
    </li>
  )
}

interface ChartProps {
  lanes: PairLane[]
  laps: number
  currentLap: number
  neutralisedLaps: number[]
  activeIds: Set<string>
}

function TimelineChart({ lanes, laps, currentLap, neutralisedLaps, activeIds }: ChartProps) {
  const x = (lap: number) => lapPct(lap, laps)
  // Every tenth lap, short of the finish, which has its own label.
  const ticks = Array.from({ length: Math.floor(laps / 10) }, (_, i) => (i + 1) * 10).filter((t) => t < laps)

  return (
    <div className="overflow-x-auto">
      <div className="relative min-w-[640px]">
        {/* Shading and playhead sit behind the lanes, over the bar area only. */}
        <div className="pointer-events-none absolute bottom-6 right-0 top-0" style={{ left: LABEL_W }} aria-hidden>
          {lapRuns(neutralisedLaps).map(([a, b]) => (
            <div key={a} className="absolute inset-y-0 bg-sc/15" style={{ left: `${x(a)}%`, width: `${x(b + 1) - x(a)}%` }} />
          ))}
          {ticks.map((t) => (
            <div key={t} className="absolute inset-y-0 w-px bg-ink-600" style={{ left: `${x(t)}%` }} />
          ))}
          <div className="absolute inset-y-0 w-0.5 bg-white" style={{ left: `${x(currentLap + 0.5)}%` }} />
        </div>

        <ol className="relative">
          {lanes.map((lane) => (
            <LaneRow key={lane.battleId} lane={lane} laps={laps} active={activeIds.has(lane.battleId)} />
          ))}
        </ol>

        <div className="relative h-6 font-mono text-xs text-mute" style={{ marginLeft: LABEL_W }}>
          <span className="absolute bottom-0 left-0">L1</span>
          {ticks.map((t) => (
            <span key={t} className="absolute bottom-0 -translate-x-1/2" style={{ left: `${x(t)}%` }}>
              L{t}
            </span>
          ))}
          <span className="absolute bottom-0 right-0">L{laps}</span>
        </div>
      </div>
    </div>
  )
}

interface BattleTimelineProps {
  timeline: Timeline
  currentLap: number | null | undefined
  totalLaps: number | null | undefined
  activeIds: Set<string>
}

export function BattleTimeline({ timeline, currentLap, totalLaps, activeIds }: BattleTimelineProps) {
  const [showAll, setShowAll] = useState(false)
  if (!currentLap) return null

  const allLanes = pairLanes(timeline.episodes)
  const lanes = showAll ? allLanes : mostRecentLanes(allLanes, COLLAPSED_PAIRS)

  return (
    <section aria-label="Battle timeline" className="rounded-[10px] border border-ink-500 bg-ink-800 p-5">
      <div className="mb-4 flex flex-wrap items-baseline justify-between gap-x-4 gap-y-2">
        <h2 className="font-display text-xl font-extrabold uppercase tracking-[0.04em]">Battle timeline</h2>
        <Legend />
      </div>

      {lanes.length === 0 ? (
        <p className="py-6 text-center text-sm text-mute">Battles will appear here lap by lap as they are detected.</p>
      ) : (
        <TimelineChart
          lanes={lanes}
          laps={Math.max(totalLaps ?? 0, currentLap)}
          currentLap={currentLap}
          neutralisedLaps={timeline.neutralisedLaps}
          activeIds={activeIds}
        />
      )}

      <p className="mt-3 text-[13px] text-mute">
        {timeline.startLap && timeline.startLap > 1
          ? `Tracked from lap ${timeline.startLap}, when you tuned in. Faded bars have ended.`
          : 'Faded bars have ended.'}
      </p>
      {allLanes.length > COLLAPSED_PAIRS && (
        <button
          type="button"
          onClick={() => setShowAll((v) => !v)}
          className="mt-2 min-h-[40px] rounded-md border border-ink-500 px-3 text-[13px] text-mute-strong hover:border-mute hover:text-white"
          aria-expanded={showAll}
        >
          {showAll ? 'Show recent pairs only' : `Show all ${allLanes.length} pairs (${allLanes.length - lanes.length} more)`}
        </button>
      )}
    </section>
  )
}
