/**
 * The header band: what race this is, where it is, and - in replay - that it
 * is a recording.
 *
 *   [REPLAY] 2025 HUNGARIAN GRAND PRIX   Hungaroring    LAP 34/70  0:52:18  5x
 *   ███████████▒▒███████░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░
 */
'use client'

import { useRaceClock } from '../hooks/useRaceClock'
import { formatRaceClock } from '../lib/format'
import { lapPct, lapRuns } from '../lib/laps'
import type { ReplayStatus, SessionStatus } from '../types/api'

interface RaceProgressProps {
  pct: number
  totalLaps?: number | null
  /** Neutralised laps seen since the page opened, drawn over the bar. */
  neutralisedLaps: number[]
}

function RaceProgress({ pct, totalLaps, neutralisedLaps }: RaceProgressProps) {
  // Without a race length there is no scale to place the laps on.
  const runs = totalLaps
    ? lapRuns(neutralisedLaps).map(([first, last]) => ({
        first,
        label: first === last ? `${first}` : `${first}–${last}`,
        noun: first === last ? 'lap' : 'laps',
        left: lapPct(first, totalLaps),
        width: lapPct(last + 1, totalLaps) - lapPct(first, totalLaps),
      }))
    : []

  return (
    <div className="mx-auto max-w-[1360px] px-4 pb-3.5 md:px-6">
      <div
        className="relative h-2 overflow-hidden rounded bg-ink-600"
        role="progressbar"
        aria-valuenow={Math.round(pct)}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-label="Race progress"
      >
        <div
          className="absolute inset-y-0 left-0 bg-f1-red transition-[width] duration-1000 ease-linear"
          style={{ width: `${pct}%` }}
        />
        {runs.map((r) => (
          <div
            key={r.first}
            className="absolute inset-y-0 bg-sc"
            style={{ left: `${r.left}%`, width: `${r.width}%` }}
            title={`Neutralised, ${r.noun} ${r.label}`}
          />
        ))}
      </div>
      <div className="mt-1.5 flex justify-between font-mono text-xs text-mute">
        <span>L1</span>
        {runs.length > 0 && <span className="text-sc">SC {runs.map((r) => `L${r.label}`).join(', ')}</span>}
        <span>{totalLaps ? `L${totalLaps}` : 'Finish'}</span>
      </div>
    </div>
  )
}

interface HeaderBandProps {
  replay?: boolean
  title: string
  subtitle?: string | null
  lap?: number | null
  totalLaps?: number | null
  clock?: string | null
  speed?: number | null
  /** Null hides the progress bar. */
  progressPct: number | null
  neutralisedLaps?: number[]
}

function HeaderBand({
  replay = false,
  title,
  subtitle,
  lap,
  totalLaps,
  clock,
  speed,
  progressPct,
  neutralisedLaps = [],
}: HeaderBandProps) {
  return (
    <header className="border-b border-ink-600 bg-ink-900">
      <div className="mx-auto flex max-w-[1360px] flex-wrap items-center gap-x-6 gap-y-3 px-4 py-3.5 md:px-6">
        <div className="flex min-w-0 flex-[1_1_360px] flex-wrap items-center gap-x-3 gap-y-1">
          {replay && (
            <span className="rounded-[3px] bg-f1-red px-2.5 py-1 font-display text-sm font-extrabold tracking-[0.08em] text-white">
              REPLAY
            </span>
          )}
          <h1 className="font-display text-[22px] font-bold uppercase tracking-[0.02em]">{title}</h1>
          {subtitle && <span className="text-sm text-mute">{subtitle}</span>}
        </div>

        <div className="flex flex-wrap items-center gap-5">
          {lap ? (
            <div className="flex items-baseline gap-1.5">
              <span className="font-display text-sm font-semibold tracking-[0.08em] text-mute">LAP</span>
              <span className="font-mono text-[26px] font-bold tnum">{lap}</span>
              {totalLaps && <span className="font-mono text-base text-mute tnum">/{totalLaps}</span>}
            </div>
          ) : null}
          {clock && (
            <span className="font-mono text-xl font-medium text-mute-soft tnum" aria-label="Race time since lights out">
              {clock}
            </span>
          )}
          {speed ? (
            <span
              className="rounded-md border border-ink-500 px-3 py-1.5 font-mono text-sm font-bold text-mute-strong"
              title="Everyone watches the same broadcast, so playback speed is set by the server"
            >
              {speed}x
            </span>
          ) : null}
        </div>
      </div>

      {progressPct !== null && (
        <RaceProgress pct={progressPct} totalLaps={totalLaps} neutralisedLaps={neutralisedLaps} />
      )}
    </header>
  )
}

export function ReplayHeader({ status, neutralisedLaps }: { status: ReplayStatus; neutralisedLaps: number[] }) {
  const elapsed = useRaceClock(status)
  const race = [status.year, status.meeting_name].filter(Boolean).join(' ')

  return (
    <HeaderBand
      replay
      title={race || 'Replay'}
      subtitle={[status.circuit, 'Recorded race, not live'].filter(Boolean).join(' · ')}
      lap={status.lap}
      totalLaps={status.total_laps}
      clock={elapsed !== null ? formatRaceClock(elapsed) : null}
      speed={status.speed}
      progressPct={status.progress_pct ?? 0}
      neutralisedLaps={neutralisedLaps}
    />
  )
}

export function LiveHeader({ session }: { session: SessionStatus | undefined }) {
  const lap = session?.current_lap
  const total = session?.total_laps
  return (
    <HeaderBand
      title={session?.meeting_name ?? 'F1 Battle Detector'}
      subtitle={session?.session_name}
      lap={lap}
      totalLaps={total}
      progressPct={lap && total ? (lap / total) * 100 : null}
    />
  )
}
