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
    <div className="runs-page">
      <div className="toolbar">
        <div className="segmented">
          {filters.map((f) => <button key={f} className={filter === f ? 'active' : ''} onClick={() => setFilter(f)}>{f === 'semua' ? 'Semua' : f.charAt(0).toUpperCase() + f.slice(1)}</button>)}
        </div>
        <button className="icon-button refresh-btn" onClick={load} title="Muat ulang" aria-label="Muat ulang"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-2.64-6.36" /><polyline points="21 3 21 9 15 9" /></svg></button>
      </div>
      {loading && <div className="panel loading">Memuat…</div>}
      {!loading && error && <div className="panel error">Gagal memuat run: {error}<br /><button className="button" onClick={load}>Coba lagi</button></div>}
      {!loading && !error && (
        <div className="runs-grid">
          <section className="panel section runs-list">
            <div className="section-title">RUNS</div>
            {shown.length === 0 && <div className="empty">{runs.length ? 'Tidak ada run dengan status ini.' : 'Belum ada run.'}</div>}
            <div className="run-cards">
              {shown.map((r) => (
                <article key={r.id} className={`card run-card${selectedId === r.id ? ' active' : ''}`} onClick={() => openTrace(r)}>
                  <div className="run-card-top">
                    <strong className="mono">{r.id}</strong>
                    <span className="dim mono">{r.target_id}</span>
                    {r.status === 'running' && <button className="button danger small-btn run-stop" onClick={(e) => { e.stopPropagation(); stop(r) }}>Stop</button>}
                  </div>
                  <div className="run-card-meta">
                    <span className="dim">{r.role}</span>
                    <span className={`pill ${statusClass(r.status)}`}>{r.status}</span>
                    <span className="dim mono small">{duration(r) ?? '—'} · exit {r.exit_code ?? '—'}</span>
                  </div>
                </article>
              ))}
            </div>
          </section>
          <section className="panel section runs-trace">
            <div className="section-title">AGENT TRACE {selectedId && <span className="mono dim small">· {selectedId}</span>}<span className="pill blue runs-live">LIVE · WS</span></div>
            {!selectedId && <div className="empty">Pilih run untuk melihat transkrip.</div>}
            {selectedId && transcript.loading && <div className="loading">Memuat…</div>}
            {selectedId && transcript.error && <div className="error">Gagal memuat transkrip: {transcript.error}<div className="empty-action"><button className="button" onClick={() => openTrace({ id: selectedId })}>Coba lagi</button></div></div>}
            {selectedId && !transcript.loading && !transcript.error && (
              <div className="trace-cards">
                <h4 className="trace-h">Pesan</h4>
                {transcript.messages.length === 0 && <div className="empty">Tidak ada pesan.</div>}
                {transcript.messages.map((m: any, i: number) => <div key={i} className="card trace-card"><div className="trace-card-role"><span className="badge blue">{m.role}</span><span className="dim mono small">seq {m.seq}</span></div><div className="trace-card-body">{m.content ?? JSON.stringify(m.tool_calls ?? null)}</div></div>)}
                <h4 className="trace-h">Tool</h4>
                {transcript.tools.length === 0 && <div className="empty">Tidak ada tool invocation.</div>}
                {transcript.tools.map((t: any) => <div key={t.seq} className={`card trace-card${t.in_scope === false ? ' out-of-scope' : ''}`}><div className="trace-card-role"><span className="badge blue">{t.tool_name}</span><span className="dim mono small">exit {t.exit_code ?? '—'} · {t.duration_ms ?? '—'}ms</span></div>{t.target_host && <div className="dim mono small">{t.target_host}</div>}</div>)}
              </div>
            )}
          </section>
        </div>
      )}
    </div>
  )
}
function statusClass(s: string) { return s === 'running' ? 'blue' : s === 'succeeded' ? 'green' : s === 'failed' || s === 'killed' || s === 'timeout' || s === 'orphaned' ? 'red' : '' }
function duration(r: any): string | null {
  if (!r.started_at) return null
  const start = new Date(r.started_at).getTime()
  const end = r.ended_at ? new Date(r.ended_at).getTime() : Date.now()
  if (Number.isNaN(start) || Number.isNaN(end)) return null
  const s = Math.max(0, Math.round((end - start) / 1000))
  return s >= 60 ? `${Math.floor(s / 60)}m ${s % 60}s` : `${s}s`
}
