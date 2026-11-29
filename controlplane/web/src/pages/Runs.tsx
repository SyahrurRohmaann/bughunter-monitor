import { useCallback, useEffect, useRef, useState } from 'react'
import { get, send } from '../api'

// Status enum worker_runs (migrations/001_init.sql): running|succeeded|failed|
// timeout|killed|orphaned. Filter 'completed' tidak pernah cocok dengan data
// nyata, jadi tidak ditampilkan sebagai pilihan.
const filters = ['semua', 'running', 'succeeded', 'failed', 'timeout', 'killed', 'orphaned'] as const

export function Runs({ refreshToken = 0 }: { refreshToken?: number }) {
  const [filter, setFilter] = useState<string>('semua')
  const [runs, setRuns] = useState<any[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [transcript, setTranscript] = useState<{ loading: boolean; error: string; messages: any[]; tools: any[] }>({ loading: false, error: '', messages: [], tools: [] })
  // Sama seperti Overview: hasil permintaan lama tidak boleh menimpa yang baru.
  const generation = useRef(0)

  const load = useCallback(() => {
    const mine = ++generation.current
    setLoading(true); setError('')
    get('/api/runs?limit=200')
      .then((res) => { if (mine === generation.current) setRuns(res.items) })
      .catch((e) => { if (mine === generation.current) setError(e.message) })
      .finally(() => { if (mine === generation.current) setLoading(false) })
  }, [])
  // Mount + setiap kill switch berubah (run bisa dibunuh di server).
  useEffect(() => { load() }, [load, refreshToken])

  function openTrace(run: any) {
    setSelectedId(run.id)
    setTranscript({ loading: true, error: '', messages: [], tools: [] })
    Promise.all([
      get(`/api/runs/${run.id}/messages?limit=100`),
      get(`/api/runs/${run.id}/tools?limit=100`),
    ]).then(([m, t]) => setTranscript({ loading: false, error: '', messages: m.items, tools: t.items }))
      .catch((e) => setTranscript({ loading: false, error: e.message, messages: [], tools: [] }))
  }

  async function stop(run: any) {
    if (!confirm(`Hentikan run ${run.id}?`)) return
    try { await send(`/api/runs/${run.id}/stop`, 'POST'); load() } catch (e: any) { alert(e.message) }
  }

  const shown = filter === 'semua' ? runs : runs.filter((r) => r.status === filter)

  return (
    <div>
      <div className="toolbar">
        <div className="segmented">
          {filters.map((f) => <button key={f} className={filter === f ? 'active' : ''} onClick={() => setFilter(f)}>{f === 'semua' ? 'Semua' : f.charAt(0).toUpperCase() + f.slice(1)}</button>)}
        </div>
        <button className="icon-button refresh-btn" onClick={load} title="Muat ulang" aria-label="Muat ulang"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-2.64-6.36" /><polyline points="21 3 21 9 15 9" /></svg></button>
      </div>
      {loading && <div className="panel loading">Memuat…</div>}
      {!loading && error && <div className="panel error">Gagal memuat run: {error}<br /><button className="button" onClick={load}>Coba lagi</button></div>}
      {!loading && !error && runs.length === 0 && <div className="panel empty">Belum ada run.<div className="empty-action"><button className="button primary" onClick={load} title="Muat ulang" aria-label="Muat ulang"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-2.64-6.36" /><polyline points="21 3 21 9 15 9" /></svg></button></div></div>}
      {!loading && !error && runs.length > 0 && (
        <table className="table">
          <thead><tr><th>ID</th><th>Target</th><th>Role</th><th>Status</th><th>Mulai</th><th></th></tr></thead>
          <tbody>
            {shown.length === 0 && <tr><td colSpan={6} className="empty">Tidak ada run dengan status ini.</td></tr>}
            {shown.map((r) => (
              <tr key={r.id} className="clickable" onClick={() => openTrace(r)}>
                <td className="mono"><a href={`#/runs/${r.id}`}>{r.id}</a></td>
                <td>{r.target_id}</td><td>{r.role}</td>
                <td><span className={`badge ${statusClass(r.status)}`}>{r.status}</span></td>
                <td className="mono dim">{r.started_at}</td>
                <td>{r.status === 'running' && <button className="button danger" onClick={(e) => { e.stopPropagation(); stop(r) }}>STOP</button>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {selectedId && (
        <div className="drawer-right" onClick={(e) => e.target === e.currentTarget && setSelectedId(null)}>
          <div className="drawer-panel">
            <div className="drawer-head"><strong>Transkrip · {selectedId}</strong><button className="icon-button" onClick={() => setSelectedId(null)}>×</button></div>
            {transcript.loading && <div className="loading">Memuat…</div>}
            {transcript.error && <div className="error">Gagal memuat transkrip: {transcript.error}<div className="empty-action"><button className="button" onClick={() => openTrace({ id: selectedId })}>Coba lagi</button></div></div>}
            {!transcript.loading && !transcript.error && (
              <div className="drawer-body">
                <h4>Pesan</h4>
                {transcript.messages.length === 0 && <div className="empty">Tidak ada pesan.</div>}
                {transcript.messages.map((m: any, i: number) => <div key={i} className="log-line mono"><span className="dim">[{m.seq}]</span> <b>{m.role}</b> {m.content ?? JSON.stringify(m.tool_calls ?? null)}</div>)}
                <h4>Tool</h4>
                {transcript.tools.length === 0 && <div className="empty">Tidak ada tool invocation.</div>}
                {transcript.tools.map((t: any) => <div key={t.seq} className="log-line mono"><span className="dim">[{t.seq}]</span> {t.tool_name} → {t.exit_code ?? '—'}</div>)}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  )
}
function statusClass(s: string) { return s === 'running' ? 'green' : s === 'failed' || s === 'killed' || s === 'timeout' || s === 'orphaned' ? 'red' : s === 'succeeded' ? 'blue' : '' }
