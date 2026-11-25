import { get } from './api'

export type PipelineEvent = {
  id: number
  target_id: string | null
  agent_id: string
  run_id: string | null
  event_type: string
  severity: string
  payload: any
  created_at: string
}

const PAGE_SIZE = 200

/**
 * Backlog `GET /api/events` (events.py): `{items, last_id}`, `items` = id > since_id.
 *
 * Dua pertahanan terhadap celah:
 * - Halaman TERAKHIR dibaca dulu; `lastId` baru dinaikkan setelah halaman di
 *   bawahnya ikut terambil.
 * - `id` yang terlewat di dalam rentang [since, lastId] dideteksi dan dilaporkan
 *   sebagai `gaps`, karena penomoran `pipeline_events` bisa bolong (rollback
 *   mengembalikan rowid ke pool AUTOINCREMENT).
 */
export type Backlog = { items: PipelineEvent[]; lastId: number; truncated: boolean; gaps: number }

export async function fetchEventsSince(since: number, pages = 10): Promise<Backlog> {
  type Page = { since: number; items: PipelineEvent[]; lastId: number }
  const fetched: Page[] = []
  let cursor = since
  for (let i = 0; i < pages; i += 1) {
    const res = await get<{ items: PipelineEvent[]; last_id: number }>(`/api/events?since_id=${cursor}&limit=${PAGE_SIZE}`)
    const items = res.items ?? []
    const lastId = typeof res.last_id === 'number' ? res.last_id : cursor
    fetched.unshift({ since: cursor, items, lastId })
    const full = items.length >= PAGE_SIZE && lastId > cursor
    if (!full) {
      const items2 = assemble(fetched)
      return { items: items2, lastId: Math.max(since, lastId), truncated: false, gaps: countGaps(items2, since, lastId) }
    }
    cursor = lastId
  }
  const all = assemble(fetched)
  return { items: all, lastId: cursor, truncated: true, gaps: countGaps(all, since, cursor) }
}

function countGaps(items: PipelineEvent[], lo: number, hi: number): number {
  let expect = lo + 1
  let gaps = 0
  for (const item of items) {
    if (item.id > expect) gaps += item.id - expect
    expect = item.id + 1
  }
  if (hi >= expect) gaps += hi - expect + 1
  return gaps
}

function assemble(pages: { items: PipelineEvent[]; lastId: number }[]): PipelineEvent[] {
  const seen = new Map<number, PipelineEvent>()
  for (const page of pages) for (const item of page.items) seen.set(item.id, item)
  return [...seen.values()].sort((a, b) => a.id - b.id)
}

export { countGaps }
