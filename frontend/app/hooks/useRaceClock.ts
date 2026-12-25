/**
 * Race seconds since lights out, ticking between polls: it extrapolates from
 * the last status at the broadcast's speed instead of jumping every 2s.
 */
'use client'

import { useEffect, useRef, useState } from 'react'
import type { ReplayStatus } from '../types/api'

export function useRaceClock(status: ReplayStatus): number | null {
  const anchor = useRef<{ elapsed: number; at: number } | null>(null)
  const [elapsed, setElapsed] = useState<number | null>(status.elapsed_s)

  useEffect(() => {
    if (status.elapsed_s === null) return
    anchor.current = { elapsed: status.elapsed_s, at: Date.now() }
    setElapsed(status.elapsed_s)
  }, [status.elapsed_s, status.session_key])

  useEffect(() => {
    const timer = setInterval(() => {
      const a = anchor.current
      if (!a) return
      // A stoppage plays back compressed, so do not extrapolate through it.
      const rate = status.stoppage ? 0 : status.speed ?? 1
      setElapsed(a.elapsed + ((Date.now() - a.at) / 1000) * rate)
    }, 250)
    return () => clearInterval(timer)
  }, [status.speed, status.stoppage])

  return elapsed
}
