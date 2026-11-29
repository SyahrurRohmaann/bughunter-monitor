import { mockEnabled, mockResponse } from './mock'

export { mockEnabled }

export type Json = Record<string, any>
let unauthorized: (() => void) | undefined
export function onUnauthorized(fn: () => void) { unauthorized = fn }

export class ApiError extends Error {
  code?: string
  status?: number
  constructor(message: string, opts: { code?: string; status?: number } = {}) {
    super(message)
    this.name = 'ApiError'
    this.code = opts.code
    this.status = opts.status
  }
}

export async function api<T = any>(path: string, init: RequestInit = {}): Promise<T> {
  if (mockEnabled) {
    await new Promise((resolve) => setTimeout(resolve, 80))
    return mockResponse<T>(path, init)
  }
  const token = localStorage.getItem('cp_token')
  const headers = new Headers(init.headers)
  headers.set('Accept', 'application/json')
  if (init.body && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  if (token) headers.set('Authorization', `Bearer ${token}`)
  const response = await fetch(path, { ...init, headers })
  if (response.status === 401) { localStorage.removeItem('cp_token'); unauthorized?.(); throw new ApiError('Sesi kedaluwarsa', { code: 'unauthorized', status: 401 }) }
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new ApiError(body?.error?.message || `Permintaan gagal (${response.status})`,
                       { code: body?.error?.code, status: response.status })
  }
  if (response.status === 204) return undefined as T
  return response.json()
}
export const get = <T = any>(path: string) => api<T>(path)
export const send = <T = any>(path: string, method: string, body?: unknown) => api<T>(path, { method, body: body === undefined ? undefined : JSON.stringify(body) })
