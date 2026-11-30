import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { mockEnabled } from '../api'
import { ControlSocket, type WsEvent, type WsState } from '../ws'
import { fetchEventsSince, type PipelineEvent } from '../events'
import { ErrorState, Loading } from '../components/ui'

const MAX_LINES = 2000
// Tab memetakan baris event ke sumber tanpa backend: errors = severity error/
// critical; agent = ada agent_id atau event_type memuat "agent"; supervisor = sisanya.
const tabs = ['supervisor', 'agent', 'errors'] as const
type Tab = typeof tabs[number]

type Row = PipelineEvent

export function LogStream() {
  const [rows, setRows] = useState<Row[]>([])
  const [tab, setTab] = useState<Tab>('supervisor')
  const [errorsOnly, setErrorsOnly] = useState(false)
  const [search, setSearch] = useState('')
  const [paused, setPaused] = useState(false)
  const [copied, setCopied] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [ws, setWs] = useState<WsState>('connecting')
  const [lastId, setLastId] = useState(0)
  const [note, setNote] = useState('')
  const lastIdRef = useRef(0)
  const body = useRef<HTMLDivElement>(null)
  const autoScroll = useRef(true)
  const socket = useRef<ControlSocket | null>(null)
  /** Selama refetch backlog berjalan, cursor tidak dimajukan dari event live. */
  const syncing = useRef(false)
  const pendingSync = useRef(false)

  const push = useCallback((items: Row[]) => {
    setRows((prev) => {
      const seen = new Map<number, Row>()
      for (const r of prev) seen.set(r.id, r)
      for (const r of items) seen.set(r.id, r)
      const output = [...seen.values()].sort((a, b) => a.id - b.id).slice(-MAX_LINES)
      return output
    })
    const high = items.reduce((acc, r) => (r.id > acc ? r.id : acc), lastIdRef.current)
    if (high !== lastIdRef.current) {
      lastIdRef.current = high
      setLastId(high)
      if (!syncing.current) socket.current?.resumeFrom(high)
    }
  }, [])

  const loadBacklog = useCallback(async () => {
    syncing.current = true
    try {
      const { items, lastId: serverLast, truncated, gaps } = await fetchEventsSince(0, 10)
      push(items)
      if (lastIdRef.current < serverLast) {
        lastIdRef.current = serverLast
        setLastId(serverLast)
      }
      const notes: string[] = []
      if (truncated) notes.push(`Backlog >${items.length} baris; event lama ditampilkan sebagian.`)
      if (gaps > 0) notes.push(`${gaps} id tidak ada di DB (bolong, bukan hilang dari klien).`)
      setNote(notes.join(' '))
    } catch ({ message }: any) {
      setError(message || 'Gagal memuat event')
    } finally {
      syncing.current = false
      socket.current?.resumeFrom(lastIdRef.current)
      setLoading(false)
      if (pendingSync.current) {
        pendingSync.current = false
        void loadBacklog()
      }
    }
  }, [push])

  useEffect(() => {
    const control = new ControlSocket({
      onState: setWs,
      onEvent: (event: WsEvent) => {
        if (event.type !== 'event' || !event.data) return
        const id = (event.data as Row).id
        if (syncing.current) {
          // Frame masuk di tengah refetch. Bila id-nya di atas last_id REST yang
          // sudah terbaca, tidak ada celah; kalau tidak, ulangi refetch setelahnya.
          if (id > lastIdRef.current) push([event.data as Row])
          else pendingSync.current = true
          return
        }
        if (typeof event.received === 'number' && event.received > lastIdRef.current) {
          // Resume lancar: backlog sudah sampai, cukup geser cursor tanpa REST.
          lastIdRef.current = event.received
          setLastId(event.received)
        }
        push([event.data as Row])
      },
    })
    socket.current = control
    // Hook uji e2e: memutus socket agar jalur reconnect+resume diuji nyata.
    ;(window as any).__cpLogSocket = control
    setLoading(true)
    void loadBacklog().then(() => control.connect())
    return () => { control.close(); socket.current = null; delete (window as any).__cpLogSocket }
  }, [loadBacklog, push])

  useEffect(() => { if (autoScroll.current && body.current) body.current.scrollTop = body.current.scrollHeight }, [rows])
  useEffect(() => { autoScroll.current = !paused }, [paused])

  const shown = useMemo(() => {
    const needle = search.trim().toLowerCase()
    return rows.filter((r) => {
      const isErr = r.severity === 'error' || r.severity === 'critical'
      const type = String(r.event_type ?? '')
      const isAgent = Boolean(r.agent_id) || type.includes('agent')
      const tabMatch = tab === 'errors' ? isErr : tab === 'agent' ? isAgent : !isErr && !isAgent
      if (!tabMatch) return false
      if (errorsOnly && !isErr) return false
      if (needle) {
        const hay = `${r.event_type} ${r.agent_id ?? ''} ${r.target_id ?? ''} ${typeof r.payload === 'string' ? r.payload : JSON.stringify(r.payload)}`.toLowerCase()
        if (!hay.includes(needle)) return false
      }
      return true
    })
  }, [rows, tab, errorsOnly, search])
  const connected = ws === 'connected'
  const lineText = (r: Row) => `${lineTime(r.created_at)} ${r.severity} ${r.event_type} ${r.agent_id ?? ''} ${r.target_id ?? ''} ${typeof r.payload === 'string' ? r.payload : JSON.stringify(r.payload)}`.replace(/\s+/g, ' ').trim()
  const copyVisible = useCallback(() => {
    const text = shown.map(lineText).join('\n')
    navigator.clipboard?.writeText(text).then(() => { setCopied(true); window.setTimeout(() => setCopied(false), 1200) }).catch(() => {})
  }, [shown])
  return (
    <div>
      <div className="page-head"><div><div className="eyebrow mono">PIPELINE EVENTS</div><h1>Audit log</h1><p>Append-only event stream, reconnect + resume berdasarkan since_id.</p></div><button className="icon-button refresh-btn" onClick={() => { setLoading(true); setError(''); void loadBacklog() }} title="Muat ulang" aria-label="Muat ulang"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-2.64-6.36" /><polyline points="21 3 21 9 15 9" /></svg></button></div>
      <section className="panel section audit-panel">
        <div className="audit-tabs">
          <div className="audit-tabset">
            {tabs.map((t) => <button key={t} className={`audit-tab${tab === t ? ' active' : ''}`} onClick={() => setTab(t)}>{t}</button>)}
          </div>
          <span className={`status-pill ws-${ws}`} data-ws={ws}><i className={`live-dot ${connected ? 'on' : ''}`} aria-hidden="true" />{connected ? 'TERHUBUNG' : ws === 'connecting' ? 'MENYAMBUNG' : 'TERPUTUS'}</span>
          <span className="mono dim small">{rows.length} lines · last_id {lastId}</span>
        </div>
        <div className="audit-tools">
          <button className={`button small-btn${errorsOnly ? ' active' : ''}`} onClick={() => setErrorsOnly((v) => !v)}>Errors only</button>
          <button className="button small-btn" onClick={() => setPaused((v) => !v)}>{paused ? 'Resume' : 'Pause'}</button>
          <input className="input" placeholder="Cari di log…" value={search} onChange={(e) => setSearch(e.target.value)} aria-label="Cari di log" />
          <button className="button small-btn" onClick={copyVisible}>{copied ? 'Tersalin' : 'Copy'}</button>
        </div>
        {note && <div className="stub-notice">{note}</div>}
        {mockEnabled && connected && <div className="stub-notice">Mode stub aktif — event live disimulasikan lokal.</div>}
        {loading && <Loading />}
        {!loading && error && <ErrorState message={error} onRetry={() => { setLoading(true); setError(''); void loadBacklog() }} />}
        {!loading && !error && <div className="log-stream audit-body" ref={body} data-testid="log-stream" onScroll={(e) => { const el = e.currentTarget; autoScroll.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40 }}>
          {shown.length === 0 && <div className="empty">Belum ada event.</div>}
          {shown.map((r) => <div key={r.id} className={`audit-line mono ${lineTone(r)}`} data-event-id={r.id}><span className="dim">#{r.id}</span> <span className="dim">{r.created_at}</span> <span className="dim">{r.severity}</span> <b>{r.event_type}</b> <span className="dim">{r.agent_id}{r.target_id ? ` · ${r.target_id}` : ''}</span> <span className="payload">{typeof r.payload === 'string' ? r.payload : JSON.stringify(r.payload)}</span></div>)}
        </div>}
        <div className="audit-foot mono dim">streaming · reconnect + resume last_id={lastId} · buffer {shown.length}/{MAX_LINES}</div>
      </section>
    </div>
  )
}

function lineTime(iso: string | null | undefined): string {
  if (!iso) return '--:--:--'
  const m = String(iso).match(/(\d{2}:\d{2}:\d{2})/)
  return m ? m[1] : String(iso)
}
const SCOPE_VIOLATION = 'scope.violation'
const EXIT_20 = 'exit 20'
function lineTone(r: Row): string {
  const type = String(r.event_type ?? '')
  const payload = typeof r.payload === 'string' ? r.payload : JSON.stringify(r.payload ?? '')
  if (r.severity === 'error' || r.severity === 'critical' || type.includes(SCOPE_VIOLATION) || payload.includes(EXIT_20)) return 'log-err'
  if (r.severity === 'warn') return 'log-warn'
  return 'log-ok'
}
