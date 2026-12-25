/** Small display helpers shared by the battle and timing components. */
import type { Battle, Tyre } from '../types/api'

export function teamColour(hex: string | null | undefined): string {
  return hex ? `#${hex}` : '#4b5563'
}

/** A gap in seconds to the thousandth, as F1's own timing screens show it. */
export function formatGap(seconds: number): string {
  return seconds.toFixed(3)
}

/** "+0.456" for an interval, "Leader" for P1, an en dash when unknown. */
export function formatInterval(position: number, gap: number | null | undefined): string {
  if (position === 1) return 'Leader'
  if (gap === null || gap === undefined) return '–'
  return `+${formatGap(gap)}`
}

/** Gap change per minute, the unit the explanation text already uses. Always positive; see closingLabel. */
export function formatClosing(rate: number | null | undefined): string {
  if (rate === null || rate === undefined) return '–'
  return `${(Math.abs(rate) * 60).toFixed(2)}s/min`
}

/** The rate is negative while the chaser closes; once it turns, call it what it is. */
export function closingLabel(rate: number | null | undefined): 'Closing' | 'Opening' {
  return rate !== null && rate !== undefined && rate > 0 ? 'Opening' : 'Closing'
}

/** Pace delta is negative when the chaser is quicker; show it from the chaser's side. */
export function formatPace(delta: number | null | undefined): string {
  if (delta === null || delta === undefined) return '–'
  const quicker = delta < 0
  return `${quicker ? '+' : '−'}${Math.abs(delta).toFixed(2)}s/lap`
}

function tyreShort(tyre: Tyre | undefined): string | null {
  if (!tyre?.compound) return null
  return `${tyre.compound[0]}${tyre.age_laps ?? ''}`
}

/** Both cars' tyres and their ages, chaser first: "M12 vs H20". Null unless both are known. */
export function tyreMatchup(battle: Battle): string | null {
  const chaser = tyreShort(battle.chaser_tyre)
  const ahead = tyreShort(battle.ahead_tyre)
  return chaser && ahead ? `${chaser} vs ${ahead}` : null
}

/** Race time as h:mm:ss. */
export function formatRaceClock(seconds: number): string {
  const total = Math.max(0, Math.floor(seconds))
  const h = Math.floor(total / 3600)
  const m = Math.floor((total % 3600) / 60)
  const s = total % 60
  const pad = (n: number) => n.toString().padStart(2, '0')
  return `${h}:${pad(m)}:${pad(s)}`
}

/** How far the gap has moved across the trend window; negative = closing. */
export function trendDelta(trend: number[]): number | null {
  if (trend.length < 2) return null
  return trend[trend.length - 1] - trend[0]
}
