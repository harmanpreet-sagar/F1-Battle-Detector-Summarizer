/**
 * SWR hook for fetching top battles with auto-refresh.
 */
import useSWR from 'swr'
import { fetcher } from '../lib/api-client'
import type { Battle, ConnectionStatus } from '../types/api'

interface BattlesResponse {
  battles: Battle[]
  updated_at: string
}

/** How stale the live feed is, by the wall clock. */
function freshness(updatedAt: string | undefined): ConnectionStatus {
  if (!updatedAt) return 'reconnecting'
  const ageMs = Date.now() - new Date(updatedAt).getTime()
  if (ageMs < 3000) return 'live'
  if (ageMs < 10000) return 'delayed'
  return 'reconnecting'
}

export function useBattles(k: number) {
  const { data, error, isLoading } = useSWR<BattlesResponse>(
    `/api/battles/top?k=${k}`,
    fetcher,
    {
      refreshInterval: 2000,
      dedupingInterval: 1000,
      revalidateOnFocus: false,
    }
  )

  return {
    battles: data?.battles,
    connectionStatus: freshness(data?.updated_at),
    isLoading,
    error,
  }
}
