/**
 * The timing tower: all twenty cars in order, with the cars in a detected
 * battle marked. The chaser's row carries the HOT/WATCH tag; both rows get the
 * edge so the pair reads as one bracket.
 *
 * Pairs inside a second that did not score as a battle get a quieter grey edge
 * and a CLOSE tag; with nothing said about them they read as missed battles.
 */
import type { Battle, DriverState } from '../types/api'
import { formatInterval, teamColour } from '../lib/format'
import { CLOSE_GAP_S, battleMarks, closePairs } from '../lib/running-order'
import { IntensityTag } from './IntensityTag'
import { TyreBadge } from './TyreBadge'

const EDGE = { HOT: '#E10600', WATCH: '#F59E0B', CLOSE: '#6E6E80' } as const

interface RunningOrderProps {
  drivers: DriverState[]
  battles: Battle[]
  isLoading: boolean
  muted: boolean
}

function CloseTag() {
  return (
    <span
      className="rounded-[3px] border border-mute/60 px-1.5 py-0.5 font-display text-[11px] font-bold uppercase tracking-[0.1em] text-mute-strong"
      title={`Within ${CLOSE_GAP_S.toFixed(1)}s of the car ahead, but not closing or quicker, so not scored as a battle`}
    >
      Close
    </span>
  )
}

export function RunningOrder({ drivers, battles, isLoading, muted }: RunningOrderProps) {
  const sorted = [...drivers].sort((a, b) => a.position - b.position)
  // Under SC/VSC/red the whole field bunches up, so nothing is marked.
  const marks = battleMarks(muted ? [] : battles)
  const close = closePairs(muted ? [] : sorted, battles)

  return (
    <section aria-label="Running order" className="overflow-hidden rounded-lg border border-ink-600 bg-ink-850">
      <div className="flex justify-between border-b border-ink-600 px-3.5 py-3 font-display text-sm font-bold uppercase tracking-[0.08em] text-mute-strong">
        <span>Running order</span>
        <span>Int</span>
      </div>

      {sorted.length === 0 ? (
        <div className="px-3.5 py-8 text-center text-sm text-mute">
          {isLoading ? 'Loading timing…' : 'Waiting for timing data'}
        </div>
      ) : (
        <ol>
          {sorted.map((d) => {
            const mark = marks.get(d.driver_number)
            const isClose = close.chasers.has(d.driver_number) || close.targets.has(d.driver_number)
            // A battle's edge wins over a close pair's on a car that is in both.
            const edge = mark ? EDGE[mark.intensity === 'HOT' ? 'HOT' : 'WATCH'] : isClose ? EDGE.CLOSE : 'transparent'
            return (
              <li
                key={d.driver_number}
                className={`flex items-center gap-2.5 border-b border-ink-700 px-3.5 py-[7px] last:border-b-0 ${mark ? 'bg-ink-750' : ''}`}
                style={{ boxShadow: `inset 3px 0 0 ${edge}` }}
              >
                <span className="w-[22px] text-right font-mono text-[13px] text-mute tnum">{d.position}</span>
                <span className="h-[18px] w-1 shrink-0 rounded-sm" style={{ backgroundColor: teamColour(d.team_colour) }} aria-hidden />
                <span className="w-11 font-display text-lg font-bold tracking-[0.04em]" title={d.full_name}>
                  {d.name_acronym || d.driver_number}
                </span>
                <TyreBadge compound={d.tire_compound} ageLaps={d.tire_age_laps} size="sm" />
                <span className="flex-1" />
                {mark?.chaser ? (
                  <IntensityTag intensity={mark.intensity} size="sm" />
                ) : (
                  close.chasers.has(d.driver_number) && <CloseTag />
                )}
                <span className="w-[62px] text-right font-mono text-[13px] text-mute-soft tnum">
                  {formatInterval(d.position, d.gap_to_ahead_s)}
                </span>
              </li>
            )
          })}
        </ol>
      )}
    </section>
  )
}
