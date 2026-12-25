/** Fetches JSON from the backend; the fetcher every SWR hook uses. */

// Empty means same origin: the dev server proxies /api, and the container
// serves the site and the API together. Vercel sets the backend's URL.
const API_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL ?? ''

export async function fetcher(url: string) {
  const response = await fetch(`${API_BASE_URL}${url}`)

  if (!response.ok) {
    throw new Error(`API error: ${response.status}`)
  }

  return response.json()
}
