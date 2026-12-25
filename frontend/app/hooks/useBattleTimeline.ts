/**
 * Builds the battle timeline from what this page has seen.
 *
 * It starts from the lap the viewer tuned in on: the backend keeps no record
 * of earlier battles to send. The history lives in sessionStorage so a reload
 * does not wipe it.
 */
'use client'

import { useEffect, useState } from 'react'
import { advanceTimeline, emptyTimeline, loadTimeline, saveTimeline, type Timeline } from '../lib/timeline'
import type { Battle, TrackStatus } from '../types/api'

interface Options {
  sessionKey: number | null | undefined
  lap: number | null | undefined
  battles: Battle[] | undefined
  trackStatus: TrackStatus | null | undefined
}

export function useBattleTimeline({ sessionKey, lap, battles, trackStatus }: Options): Timeline {
  const key = sessionKey ?? null
  const [timeline, setTimeline] = useState<Timeline>(() => emptyTimeline(key))

  // A new race (the broadcast moved on, or a reload) swaps in its own history.
  useEffect(() => {
    setTimeline(loadTimeline(key))
  }, [key])

  useEffect(() => {
    if (!lap || !battles) return
    setTimeline((current) => {
      if (current.sessionKey !== key) return current
      const next = advanceTimeline(current, lap, battles, trackStatus)
      saveTimeline(next)
      return next
    })
  }, [key, lap, battles, trackStatus])

  return timeline
}
