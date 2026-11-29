import { useCallback, useEffect, useRef, useState } from 'react'
import { mockEnabled } from '../api'
import { ControlSocket, type WsEvent, type WsState } from '../ws'
import { fetchEventsSince, type PipelineEvent } from '../events'
import { Badge, ErrorState, Loading } from '../components/ui'

const MAX_LINES = 2000
const severities = ['semua', 'info', 'warn', 'error', 'critical'] as const

type Row = PipelineEvent

export function LogStream() {
  const [rows, setRows] = useState<Row[]>([])
  const [severity, setSeverity] = useState('semua')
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

  const shown = severity === 'semua' ? rows : rows.filter((r) => r.severity === severity)
  const connected = ws === 'connected'
  return (
    <div>
      <div className="page-head"><div><div className="eyebrow mono">PIPELINE EVENTS</div><h1>Log stream</h1><p>Append-only event stream, reconnect + resume berdasarkan since_id.</p></div><button className="icon-button refresh-btn" onClick={() => { setLoading(true); setError(''); void loadBacklog() }} title="Muat ulang" aria-label="Muat ulang"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-2.64-6.36" /><polyline points="21 3 21 9 15 9" /></svg></button></div>
      <div className="toolbar">
        <div className="segmented">{severities.map((s) => <button key={s} className={severity === s ? 'active' : ''} onClick={() => setSeverity(s)}>{s === 'semua' ? 'Semua' : s.charAt(0).toUpperCase() + s.slice(1)}</button>)}</div>
        <span className={`status-pill ws-${ws}`} data-ws={ws}><i className={`live-dot ${connected ? 'on' : ''}`} aria-hidden="true" />{connected ? 'TERHUBUNG' : ws === 'connecting' ? 'MENYAMBUNG' : 'TERPUTUS'}</span>
        <Badge tone={connected ? 'green' : ws === 'connecting' ? 'amber' : 'red'}>WS {ws.toUpperCase()}</Badge>
        <span className="mono dim small">buffer {rows.length}/{MAX_LINES} · last_id {lastId}</span>
      </div>
      {note && <div className="stub-notice">{note}</div>}
      {mockEnabled && connected && <div className="stub-notice">Mode stub aktif — event live disimulasikan lokal.</div>}
      {loading && <Loading />}
      {!loading && error && <ErrorState message={error} onRetry={() => { setLoading(true); setError(''); void loadBacklog() }} />}
      {!loading && !error && <div className="log-stream panel" ref={body} data-testid="log-stream" onScroll={(e) => { const el = e.currentTarget; autoScroll.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40 }}>
        {shown.length === 0 && <div className="empty">Belum ada event.</div>}
        {shown.map((r) => <div key={r.id} className={`log-line mono sev-${r.severity}`} data-event-id={r.id}><span className="dim">#{r.id}</span> <span className="dim">{r.created_at}</span> <Badge tone={r.severity === 'critical' || r.severity === 'error' ? 'red' : r.severity === 'warn' ? 'amber' : ''}>{r.severity.toUpperCase()}</Badge> <b>{r.event_type}</b> <span className="dim">{r.agent_id}{r.target_id ? ` · ${r.target_id}` : ''}</span> <span className="payload">{typeof r.payload === 'string' ? r.payload : JSON.stringify(r.payload)}</span></div>)}
      </div>}
    </div>
  )
}
