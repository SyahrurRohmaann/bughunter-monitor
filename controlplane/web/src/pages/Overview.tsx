import { useEffect, useState } from 'react'
import { get, mockEnabled } from '../api'

type Health = { status: string; db: string; orchestrator: { state: string; pid: number | null; workers: any[] }; version: string }
type Summary = {
  orchestrator: string
  activeRuns: number
  targets: Record<string, number>
  gatePending: number
  latestFindings: any[]
  usage: { tokens_in: number; tokens_out: number; requests: number }
}

export function Overview() {
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [data, setData] = useState<Summary | null>(null)

  useEffect(() => { load() }, [])
  function load() {
    setLoading(true); setError('')
    Promise.all([
      get<Health>('/healthz'),
      get('/api/runs?limit=200'),
      get('/api/targets?limit=200'),
      get('/api/findings?limit=5'),
      get('/api/gate/approvals?status=pending'),
      get('/api/usage'),
    ]).then(([health, runs, targets, findings, approvals, usage]) => {
      const perStatus: Record<string, number> = {}
      for (const t of targets.items) perStatus[t.status] = (perStatus[t.status] || 0) + 1
      setData({
        orchestrator: health.orchestrator?.state ?? 'unknown',
        activeRuns: runs.items.filter((r: any) => r.status === 'running').length,
        targets: perStatus,
        gatePending: approvals.total,
        latestFindings: findings.items,
        usage,
      })
      setLoading(false)
    }).catch((e) => { setError(e.message); setLoading(false) })
  }

  if (loading) return <div className="panel loading">Memuat…</div>
  if (error) return <div className="panel error">Gagal memuat: {error}<br /><button className="button" onClick={load}>Coba lagi</button></div>
  if (!data) return null
  return (
    <div>
      <div className="overview-grid">
        <StatCard label="ORCHESTRATOR" value={data.orchestrator} tone={data.orchestrator === 'active' ? 'green' : 'amber'} />
        <StatCard label="RUN AKTIF" value={data.activeRuns} />
        <StatCard label="GATE PENDING" value={data.gatePending} tone={data.gatePending > 0 ? 'amber' : ''} />
        <StatCard label="TOKENS IN" value={data.usage.tokens_in} />
        <StatCard label="TOKENS OUT" value={data.usage.tokens_out} />
        <StatCard label="REQUESTS" value={data.usage.requests} />
      </div>
      <div className="overview-cols">
        <section className="panel section">
          <h3>Target per status</h3>
          <dl className="kv-list">
            {(['queued', 'active', 'blocked', 'completed', 'quarantined'] as const).map((s) => (
              <div key={s}><dt>{s}</dt><dd>{data.targets[s] ?? 0}</dd></div>
            ))}
          </dl>
        </section>
        <section className="panel section">
          <h3>Temuan terakhir</h3>
          {data.latestFindings.length === 0 ? <div className="empty">Belum ada temuan.</div> : (
            <table className="table"><thead><tr><th>Judul</th><th>Severity</th><th>Status</th><th>Waktu</th></tr></thead>
              <tbody>{data.latestFindings.map((f: any) => (
                <tr key={f.id}><td><a href={`#/findings?open=${f.id}`}>{f.title}</a></td><td><span className={`badge ${sevClass(f.severity)}`}>{f.severity}</span></td><td>{f.status}</td><td className="mono dim">{f.created_at}</td></tr>
              ))}</tbody></table>
          )}
        </section>
      </div>
    </div>
  )
}

function StatCard({ label, value, tone = '' }: { label: string; value: number | string; tone?: string }) {
  return <div className={`card stat-card ${tone}`}><small>{label}</small><strong>{value}</strong></div>
}
function sevClass(s: string) { return s === 'critical' ? 'red' : s === 'high' ? 'amber' : s === 'medium' ? 'blue' : '' }
export const _mockNote = mockEnabled
