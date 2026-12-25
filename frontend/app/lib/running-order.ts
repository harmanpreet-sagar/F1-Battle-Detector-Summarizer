/** Works out which cars the timing tower marks. */
import type { Battle, BattleIntensity, DriverState } from '../types/api'

/** Gap to the car ahead under which a pair is worth noting even when it isn't a battle. */
export const CLOSE_GAP_S = 1.0

interface BattleMark {
  intensity: BattleIntensity
  chaser: boolean
}

/** Each battling car's mark, by driver number. */
export function battleMarks(battles: Battle[]): Map<number, BattleMark> {
  const marks = new Map<number, BattleMark>()
  for (const b of battles) {
    // A car can be the chaser of one pair and the target of another; the
    // chaser role carries the tag, so it wins.
    marks.set(b.chaser_driver_number, { intensity: b.intensity, chaser: true })
    if (!marks.get(b.ahead_driver_number)?.chaser) {
      marks.set(b.ahead_driver_number, { intensity: b.intensity, chaser: false })
    }
  }
  return marks
}

/**
 * Adjacent pairs under CLOSE_GAP_S that are not already a battle, as the
 * chasers' and the targets' driver numbers. Not stability-filtered like real
 * battles, so a pair can blink as its gap crosses the threshold.
 */
export function closePairs(sorted: DriverState[], battles: Battle[]): { chasers: Set<number>; targets: Set<number> } {
  const battleIds = new Set(battles.map((b) => `${b.chaser_driver_number}_${b.ahead_driver_number}`))
  const chasers = new Set<number>()
  const targets = new Set<number>()
  for (let i = 1; i < sorted.length; i++) {
    const ahead = sorted[i - 1]
    const chaser = sorted[i]
    const gap = chaser.gap_to_ahead_s
    if (gap === null || gap === undefined || gap <= 0 || gap >= CLOSE_GAP_S) continue
    if (battleIds.has(`${chaser.driver_number}_${ahead.driver_number}`)) continue
    chasers.add(chaser.driver_number)
    targets.add(ahead.driver_number)
  }
  return { chasers, targets }
}
