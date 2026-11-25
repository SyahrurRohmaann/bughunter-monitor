import { useEffect, useState } from 'react'
import { get, mockEnabled } from '../api'

type Health = { status: string; db: string; orchestrator: { state: string; pid: number | null; workers: any[] }; version: string }
type Usage = { tokens_in: number; tokens_out: number; requests: number }
/** Baris `GET /api/runs?status=running` (serialize_run). */
type RunRow = { id: string; target_id: string; role: string; pid: number | null; started_at: string | null }
/** Baris `GET /api/gate/approvals?status=pending` (serialize_gate). */
type GateRow = { id: string; target_id: string; gate_name: string; required_action: string; created_at: string | null }
/** `null` = endpoint gagal; kartu menampilkan `—`, bukan angka karangan. */
type Summary = {
  orchestrator: string | null
  activeRuns: number | null
  targets: Record<string, number> | null
  gatePending: number | null
  latestFindings: any[] | null
  usage: Usage | null
  runningRuns: RunRow[] | null
  pendingGates: GateRow[] | null
}

/** Ambil nilai dari hasil allSettled, atau null bila promise ditolak. */
function settled<T>(result: PromiseSettledResult<T>): T | null {
  return result.status === 'fulfilled' ? result.value : null
}

export function Overview() {
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [data, setData] = useState<Summary | null>(null)

  useEffect(() => { load() }, [])
  function load() {
    setLoading(true); setError('')
    // allSettled: satu endpoint gagal (mis. /api/usage pernah 500) tidak boleh
    // menjatuhkan seluruh halaman atau memunculkan angka palsu.
    Promise.allSettled([
      get<Health>('/healthz'),
      get('/api/runs?limit=200'),
      get('/api/targets?limit=200'),
      get('/api/findings?limit=5'),
      // Satu permintaan untuk hitungan + panel: `total` tetap akurat meski
      // daftar dibatasi 50 baris.
      get('/api/gate/approvals?status=pending&limit=50'),
      get<Usage>('/api/usage'),
      get('/api/runs?status=running&limit=50'),
    ]).then(([healthRes, runsRes, targetsRes, findingsRes, approvalsRes, usageRes, runningRes]) => {
      const health = settled(healthRes)
      const runs = settled(runsRes)
      const targets = settled(targetsRes)
      const findings = settled(findingsRes)
      const approvals = settled(approvalsRes)
      const usage = settled(usageRes)
      const running = settled(runningRes)

      const perStatus: Record<string, number> | null = targets
        ? (() => {
            const acc: Record<string, number> = {}
            for (const t of targets.items ?? []) acc[t.status] = (acc[t.status] || 0) + 1
            return acc
          })()
        : null

      setData({
        orchestrator: health?.orchestrator?.state ?? null,
        activeRuns: runs ? (runs.items ?? []).filter((r: any) => r.status === 'running').length : null,
        targets: perStatus,
        gatePending: typeof approvals?.total === 'number' ? approvals.total : null,
        latestFindings: findings ? (findings.items ?? []) : null,
        usage: usage ?? null,
        runningRuns: running ? (running.items ?? []).filter((r: any) => r.status === 'running') : null,
        pendingGates: approvals ? (approvals.items ?? []) : null,
      })
      // Galat halaman hanya bila SEMUA sumber gagal — selain itu tiap kartu
      // menampilkan `—` dan section yang berhasil tetap tampil.
      const results = [healthRes, runsRes, targetsRes, findingsRes, approvalsRes, usageRes, runningRes]
      const allFailed = results.every((r) => r.status === 'rejected')
      if (allFailed) {
        const first = results.find((r): r is PromiseRejectedResult => r.status === 'rejected')
        setError(first?.reason?.message ?? 'Semua permintaan gagal')
      }
      setLoading(false)
    }).catch((e: any) => { setError(e?.message || 'Gagal memuat overview'); setLoading(false) })
  }

  if (loading) return <div className="panel loading">Memuat…</div>
  if (error) return <div className="panel error">Gagal memuat: {error}<br /><button className="button" onClick={load}>Coba lagi</button></div>
  if (!data) return null
  return (
    <div>
      <div className="overview-grid">
        <StatCard label="ORCHESTRATOR" value={data.orchestrator ?? DASH} tone={data.orchestrator == null ? '' : data.orchestrator === 'active' ? 'green' : 'amber'} />
        <StatCard label="RUN AKTIF" value={data.activeRuns ?? DASH} />
        <StatCard label="GATE PENDING" value={data.gatePending ?? DASH} tone={data.gatePending != null && data.gatePending > 0 ? 'amber' : ''} />
        <StatCard label="TOKENS IN" value={data.usage?.tokens_in ?? DASH} />
        <StatCard label="TOKENS OUT" value={data.usage?.tokens_out ?? DASH} />
        <StatCard label="REQUESTS" value={data.usage?.requests ?? DASH} />
      </div>
      <div className="overview-cols">
        <section className="panel section">
          <h3>Target per status</h3>
          <dl className="kv-list">
            {(['queued', 'active', 'blocked', 'completed', 'quarantined'] as const).map((s) => (
              <div key={s}><dt>{s}</dt><dd>{data.targets ? (data.targets[s] ?? 0) : DASH}</dd></div>
            ))}
          </dl>
        </section>
        <section className="panel section">
          <h3>Temuan terakhir</h3>
          {data.latestFindings === null ? <div className="empty">Tidak tersedia — gagal memuat temuan.</div> : data.latestFindings.length === 0 ? <div className="empty">Belum ada temuan.</div> : (
            <table className="table"><thead><tr><th>Judul</th><th>Severity</th><th>Status</th><th>Waktu</th></tr></thead>
              <tbody>{data.latestFindings.map((f: any) => (
                <tr key={f.id}><td><a href={`#/findings?open=${f.id}`}>{f.title}</a></td><td><span className={`badge ${sevClass(f.severity)}`}>{f.severity}</span></td><td>{f.status}</td><td className="mono dim">{f.created_at}</td></tr>
              ))}</tbody></table>
          )}
        </section>
      </div>
      <div className="overview-cols overview-cols-row">
        <section className="panel section">
          <h3>Run aktif</h3>
          {data.runningRuns === null ? <div className="empty">Tidak tersedia — gagal memuat run.</div> : data.runningRuns.length === 0 ? <div className="empty">Tidak ada run berstatus running.</div> : (
            <table className="table"><thead><tr><th>Run</th><th>Target</th><th>Role</th><th>PID</th><th>Mulai</th></tr></thead>
              <tbody>{data.runningRuns.map((r) => (
                <tr key={r.id}><td className="mono"><a href={`#/runs/${r.id}`}>{r.id}</a></td><td className="mono">{r.target_id}</td><td>{r.role}</td><td className="mono">{r.pid ?? DASH}</td><td className="mono dim">{r.started_at ?? DASH}</td></tr>
              ))}</tbody></table>
          )}
        </section>
        <section className="panel section">
          <h3>Gate menunggu</h3>
          {data.pendingGates === null ? <div className="empty">Tidak tersedia — gagal memuat gate.</div> : data.pendingGates.length === 0 ? <div className="empty">Tidak ada gate pending.</div> : (
            <table className="table"><thead><tr><th>Gate</th><th>Target</th><th>Aksi</th><th>Dibuat</th></tr></thead>
              <tbody>{data.pendingGates.map((g) => (
                <tr key={g.id}><td><span className="badge amber">{g.gate_name}</span></td><td className="mono">{g.target_id}</td><td>{g.required_action}</td><td className="mono dim">{g.created_at ?? DASH}</td></tr>
              ))}</tbody></table>
          )}
        </section>
      </div>
    </div>
  )
}

/** Penanda "tidak ada data" — berlaku bila endpoint gagal, bukan angka 0. */
const DASH = '—'

function StatCard({ label, value, tone = '' }: { label: string; value: number | string; tone?: string }) {
  return <div className={`card stat-card ${tone}`}><small>{label}</small><strong>{value}</strong></div>
}
function sevClass(s: string) { return s === 'critical' ? 'red' : s === 'high' ? 'amber' : s === 'medium' ? 'blue' : '' }
export const _mockNote = mockEnabled
