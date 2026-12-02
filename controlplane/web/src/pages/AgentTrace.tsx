import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { get } from '../api'
import { ControlSocket } from '../ws'
import { EmptyState, ErrorState, Loading } from '../components/ui'

/**
 * Transkrip agent (04-api-spec.md §34–§35), SUMBER ASLI:
 *   GET /api/runs/{id}/messages?after_seq&limit  -> {items, next_seq}
 *   GET /api/runs/{id}/tools?limit&offset        -> {items, total}
 *
 * Aturan tampilan:
 * - `in_scope === false`  -> baris merah (var --red / --red-bg), penanda "OUT OF SCOPE".
 * - `in_scope === null`   -> tanpa penanda. `null` = tool tanpa konsekuensi
 *   jaringan ("tidak diperiksa"), BUKAN pelanggaran. Menyamakannya dengan false
 *   membuat 80% transkrip tampak merah dan penanda kehilangan arti.
 * - Pesan `role:"tool"` ditautkan ke tool_invocation lewat `tool_call_id` ↔
 *   `tool_calls[].id`, karena tool_invocations hanya punya `seq` pesan asal.
 */
const PAGE = 200

type Msg = { run_id: string; seq: number; role: string; content: string | null; tool_calls: any[] | null; tool_call_id: string | null; created_at: string }
type Tool = { run_id: string; seq: number; tool_name: string; args: any; target_host: string | null; in_scope: boolean | null; exit_code: number | null; output_excerpt: string | null; duration_ms: number | null; created_at: string }

export function AgentTrace({ runId }: { runId: string }) {
  const [messages, setMessages] = useState<Msg[]>([])
  const [tools, setTools] = useState<Tool[]>([])
  const [toolTotal, setToolTotal] = useState<number | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const inFlight = useRef(false)
  const pending = useRef(false)
  const cursorSeq = useRef(0)
  const cursorTool = useRef(0)

  const load = useCallback(async () => {
    if (inFlight.current) { pending.current = true; return }
    inFlight.current = true
    if (messages.length === 0 && tools.length === 0) setLoading(true)
    setError('')
    try {
      for (;;) {
        pending.current = false
        // Inkremental (04-api-spec §34-§35): event WS hanya menambah apa yang
        // belum ada (`after_seq`/`offset` kursor), bukan menarik ulang seluruh
        // transkrip per event — untuk run panjang itu ratusan GET berulang.
        const newMsgs: Msg[] = []
        for (let guard = 0; guard < 100; guard += 1) {
          const page = await get<{ items: Msg[]; next_seq: number }>(`/api/runs/${runId}/messages?after_seq=${cursorSeq.current}&limit=${PAGE}`)
          const items = page.items ?? []
          newMsgs.push(...items)
          if (items.length) cursorSeq.current = page.next_seq
          if (items.length < PAGE) break
        }
        const newTools: Tool[] = []
        let total: number | null = null
        for (let guard = 0; guard < 100; guard += 1) {
          const page = await get<{ items: Tool[]; total: number }>(`/api/runs/${runId}/tools?limit=${PAGE}&offset=${cursorTool.current}`)
          const items = page.items ?? []
          // `total` dari server; bila field hilang, tetap null (`—`), bukan 0 karangan.
          if (typeof page.total === 'number') total = page.total
          newTools.push(...items)
          if (items.length) cursorTool.current += items.length
          if (items.length < PAGE || (total !== null && cursorTool.current >= total)) break
        }
        if (newMsgs.length) setMessages((prev) => [...prev, ...newMsgs])
        if (newTools.length) setTools((prev) => [...prev, ...newTools])
        if (typeof total === 'number') setToolTotal(total)
        if (!pending.current) break
      }
    } catch (e: any) {
      setError(e?.message || 'Gagal memuat transkrip')
    } finally {
      inFlight.current = false
      setLoading(false)
    }
  }, [runId, messages.length, tools.length])

  const reset = useCallback(() => {
    cursorSeq.current = 0
    cursorTool.current = 0
    setMessages([])
    setTools([])
    setToolTotal(null)
  }, [])

  useEffect(() => { reset(); void load() }, [load, reset])

  // Live: event milik run ini memicu muat ulang (di-debounce lewat inFlight).
  useEffect(() => {
    const socket = new ControlSocket({ onEvent: (event) => { if (event.run_id === runId) void load() } })
    socket.connect()
    return () => socket.close()
  }, [load, runId])

  const rows = useMemo(() => {
    const callsToTool = new Map<string, Tool>()
    for (const tool of tools) {
      const msg = messages.find((m) => m.seq === tool.seq)
      for (const call of msg?.tool_calls ?? []) {
        if (call?.id && !callsToTool.has(call.id)) callsToTool.set(call.id, tool)
      }
    }
    const items = [
      ...messages.map((m) => ({ kind: 'message' as const, order: m.seq, key: `m-${m.seq}`, msg: m, tool: m.tool_call_id ? callsToTool.get(m.tool_call_id) : undefined })),
      // only tool invocations without a visible message row (e.g. pruned transcript)
      ...tools.filter((t) => !messages.some((m) => m.seq === t.seq)).map((t) => ({ kind: 'tool' as const, order: t.seq, key: `t-${t.seq}-${t.tool_name}`, msg: undefined, tool: t })),
    ]
    return items.sort((a, b) => a.order - b.order)
  }, [messages, tools])

  return (
    <div className="trace-page">
      <div className="page-head">
        <div><div className="eyebrow mono">RUN TRACE</div><h1 data-testid="trace-run-id">{runId}</h1><p>{messages.length} pesan · {toolTotal ?? '—'} tool invocation · live via WS</p></div>
        <div className="toolbar"><button className="icon-button refresh-btn" onClick={() => void load()} title="Muat ulang" aria-label="Muat ulang"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-2.64-6.36" /><polyline points="21 3 21 9 15 9" /></svg></button><a className="button" href="#/runs">Kembali ke runs</a></div>
      </div>
      {loading && rows.length === 0 && <Loading />}
      {error && <ErrorState message={error} onRetry={() => void load()} />}
      {!loading && !error && rows.length === 0 && <EmptyState>Belum ada langkah</EmptyState>}
      {!loading && !error && rows.length > 0 && (
        <div className="trace-list">
          {rows.map((row) => (row.kind === 'message'
            ? <MessageRow key={row.key} msg={row.msg!} tool={row.tool} />
            : <ToolRow key={row.key} tool={row.tool!} />))}
        </div>
      )}
    </div>
  )
}

function ScopeBadge({ tool }: { tool?: Tool }) {
  if (!tool || tool.in_scope === null || tool.in_scope === undefined) return null
  return tool.in_scope ? <span className="badge green">IN SCOPE</span> : <span className="badge red">OUT OF SCOPE</span>
}

function MessageRow({ msg, tool }: { msg: Msg; tool?: Tool }) {
  const outside = tool?.in_scope === false
  return (
    <article className={`trace-row${outside ? ' out-of-scope' : ''}`} data-seq={msg.seq} data-in-scope={tool ? String(tool.in_scope) : 'na'}>
      <div className="trace-marker mono">{msg.seq}</div>
      <div className="trace-content">
        <div className="trace-meta">
          <span className="badge blue">{msg.role}</span>
          <span className="mono dim">{msg.created_at}</span>
          {msg.tool_calls?.map((call: any) => <span key={call.id} className="badge mono">{call?.function?.name ?? call?.type ?? 'tool'}</span>)}
          <ScopeBadge tool={tool} />
        </div>
        {msg.content && <p className="trace-text">{msg.content}</p>}
        {msg.tool_calls?.map((call: any) => <pre key={call.id} className="mono raw-box small">{formatArgs(call?.function?.arguments)}</pre>)}
        {tool && (
          <div className="trace-tool mono dim">
            {tool.target_host ?? '—'} · exit {tool.exit_code ?? '—'} · {tool.duration_ms ?? '—'} ms
            {tool.output_excerpt && <pre className="mono raw-box small">{tool.output_excerpt}</pre>}
          </div>
        )}
      </div>
    </article>
  )
}

function ToolRow({ tool }: { tool: Tool }) {
  const outside = tool.in_scope === false
  return (
    <article className={`trace-row${outside ? ' out-of-scope' : ''}`} data-seq={tool.seq} data-in-scope={String(tool.in_scope)}>
      <div className="trace-marker mono">{tool.seq}</div>
      <div className="trace-content">
        <div className="trace-meta"><span className="badge blue">{tool.tool_name}</span><span className="mono dim">{tool.created_at}</span><ScopeBadge tool={tool} /></div>
        <p>{tool.target_host ?? '—'} · exit {tool.exit_code ?? '—'} · {tool.duration_ms ?? '—'} ms</p>
        {tool.output_excerpt && <pre className="mono raw-box small">{tool.output_excerpt}</pre>}
      </div>
    </article>
  )
}

function formatArgs(raw: unknown): string {
  if (typeof raw !== 'string') return JSON.stringify(raw ?? null, null, 2)
  try { return JSON.stringify(JSON.parse(raw), null, 2) } catch { return raw }
}
