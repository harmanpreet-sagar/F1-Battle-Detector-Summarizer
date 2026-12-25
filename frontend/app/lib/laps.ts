/** Lap arithmetic shared by the header's progress bar and the battle timeline. */

/** Runs of consecutive laps, e.g. [16,17,18,40] -> [[16,18],[40,40]]. */
export function lapRuns(laps: number[]): [number, number][] {
  const sorted = Array.from(new Set(laps)).sort((a, b) => a - b)
  const runs: [number, number][] = []
  for (const lap of sorted) {
    const last = runs[runs.length - 1]
    if (last && lap === last[1] + 1) last[1] = lap
    else runs.push([lap, lap])
  }
  return runs
}

/** Where a lap starts along a bar covering the whole race, 0-100. A lap ends where the next one starts. */
export function lapPct(lap: number, totalLaps: number): number {
  return ((lap - 1) / totalLaps) * 100
}
