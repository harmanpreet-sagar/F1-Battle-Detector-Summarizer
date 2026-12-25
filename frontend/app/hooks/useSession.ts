/**
 * SWR hook for fetching current session info.
 */
import useSWR from 'swr'
import { fetcher } from '../lib/api-client'
import type { SessionStatus } from '../types/api'

export function useSession() {
  const { data, error, isLoading } = useSWR<SessionStatus>(
    '/api/session/current',
    fetcher,
    {
      refreshInterval: 10000,
      revalidateOnFocus: false,
    }
  )

  return {
    session: data,
    isLoading,
    error,
  }
}
