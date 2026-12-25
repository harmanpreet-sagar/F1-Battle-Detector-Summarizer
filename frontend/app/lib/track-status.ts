import type { TrackStatus } from '../types/api'

/** Safety car, virtual safety car or red flag: the field is held, so a gap is not a fight. */
export function isNeutralised(status: TrackStatus | null | undefined): boolean {
  return status === 'sc' || status === 'vsc' || status === 'red'
}
