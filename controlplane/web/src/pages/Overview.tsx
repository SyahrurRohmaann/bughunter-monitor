import { useCallback, useEffect, useRef, useState } from 'react'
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

type Props = {
  /**
   * Dinaikkan App setiap kali operator mengubah kill switch (setelah POST
   * sukses). Perubahan nilai = muat ulang penuh; `0`/tidak ada = muat saat
   * mount. Ini bukan polling — tidak ada timer yang berdetak.
   */
  refreshToken?: number
}

export function Overview({ refreshToken = 0 }: Props) {
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [data, setData] = useState<Summary | null>(null)
  // Penghitung generasi: hasil permintaan lama yang selesai belakangan tidak
  // boleh menimpa hasil permintaan baru (syarat N11: anti data basi).
  const generation = useRef(0)

  const load = useCallback(() => {
    const mine = ++generation.current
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
      if (mine !== generation.current) return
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
    }).catch((e: any) => {
      if (mine !== generation.current) return
      setError(e?.message || 'Gagal memuat overview'); setLoading(false)
    })
  }, [])

  // Mount pertama + setiap perubahan `refreshToken` (kill switch diubah).
  useEffect(() => { load() }, [load, refreshToken])

  // Layar "Memuat…" hanya untuk muat pertama. Saat refresh (kill switch
  // berubah) data lama tetap tampil sampai hasil baru tiba — tidak berkedip
  // kosong, dan setelah selesai angkanya pasti yang baru.
  if (loading && !data) return <div className="panel loading">Memuat…</div>
  if (error) return <div className="panel error">Gagal memuat: {error}<br /><button className="button" onClick={load}>Coba lagi</button></div>
  if (!data) return null
  const orchTone = data.orchestrator == null ? '' : data.orchestrator === 'active' ? 'green' : data.orchestrator === 'paused' ? 'amber' : 'blue'
  return (
    <div>
      <section className="ov-top">
        <div className="panel ov-status">
          <div className="ov-eyebrow">ORCHESTRATOR</div>
          <div className="ov-status-row">
            <span className={`ov-state ${orchTone}`}>{data.orchestrator ?? DASH}</span>
            <span className="pill blue" data-testid="stat-active-runs">{data.activeRuns ?? DASH} / runs aktif</span>
          </div>
          <div className="ov-sub dim">Scheduler {data.orchestrator === 'paused' ? 'dijeda' : 'berjalan'} · pembaruan tiap 10 dtk</div>
        </div>
        <div className="panel ov-status">
          <div className="ov-eyebrow">METRICS</div>
          <div className="ov-kpis">
            <div className="kpi"><small>Tokens in</small><strong className="accent">{data.usage?.tokens_in ?? DASH}</strong></div>
            <div className="kpi"><small>Tokens out</small><strong className="accent">{data.usage?.tokens_out ?? DASH}</strong></div>
            <div className="kpi"><small>Requests</small><strong>{data.usage?.requests ?? DASH}</strong></div>
          </div>
        </div>
      </section>

      <div className="overview-grid">
        {(['queued', 'active', 'blocked', 'completed', 'quarantined'] as const).map((s) => (
          <StatCard key={s} label={s} value={data.targets ? (data.targets[s] ?? 0) : DASH} tone={s === 'active' ? 'green' : s === 'blocked' ? 'amber' : s === 'quarantined' ? 'red' : ''} />
        ))}
        <StatCard label="gate pending" value={data.gatePending ?? DASH} tone={data.gatePending != null && data.gatePending > 0 ? 'amber' : ''} />
      </div>

      <div className="overview-cols">
        <section className="panel section">
          <h3>Run aktif</h3>
          {data.runningRuns === null ? <div className="empty">Tidak tersedia — gagal memuat run.</div> : data.runningRuns.length === 0 ? <div className="empty">Tidak ada run berstatus running.</div> : (
            <div className="table-scroll">
            <table className="table"><thead><tr><th>Run</th><th>Target</th><th>Role</th><th>PID</th></tr></thead>
              <tbody>{data.runningRuns.map((r) => (
                <tr key={r.id}><td className="mono"><a href={`#/runs/${r.id}`}>{r.id}</a></td><td className="mono">{r.target_id}</td><td>{r.role}</td><td className="mono">{r.pid ?? DASH}</td></tr>
              ))}</tbody></table>
            </div>
          )}
        </section>
        <section className="panel section">
          <h3>Gate menunggu</h3>
          {data.pendingGates === null ? <div className="empty">Tidak tersedia — gagal memuat gate.</div> : data.pendingGates.length === 0 ? <div className="empty">Tidak ada gate pending.</div> : (
            <div className="table-scroll">
            <table className="table"><thead><tr><th>Gate</th><th>Target</th><th>Aksi</th></tr></thead>
              <tbody>{data.pendingGates.map((g) => (
                <tr key={g.id}><td><span className="badge amber">{g.gate_name}</span></td><td className="mono">{g.target_id}</td><td>{g.required_action}</td></tr>
              ))}</tbody></table>
            </div>
          )}
        </section>
      </div>

      <section className="panel section">
        <h3>Temuan terakhir</h3>
        {data.latestFindings === null ? <div className="empty">Tidak tersedia — gagal memuat temuan.</div> : data.latestFindings.length === 0 ? <div className="empty">Belum ada temuan.</div> : (
          <div className="table-scroll">
          <table className="table findings-table"><thead><tr><th>Judul</th><th>Target</th><th>Severity</th><th>Status</th><th>Waktu</th></tr></thead>
            <tbody>{data.latestFindings.map((f: any) => (
              <tr key={f.id}><td><a href={`#/findings?open=${f.id}`}>{f.title}</a></td><td className="mono">{f.target_id}</td><td><span className={`badge ${sevClass(f.severity)}`}>{f.severity}</span></td><td>{f.status}</td><td className="mono dim">{f.created_at}</td></tr>
            ))}</tbody></table>
          </div>
        )}
      </section>
    </div>
  )
}

/** Penanda "tidak ada data" — berlaku bila endpoint gagal, bukan angka 0. */
const DASH = '—'

function StatCard({ label, value, tone = '', testId }: { label: string; value: number | string; tone?: string; testId?: string }) {
  return <div className={`card stat-card ${tone}`} data-testid={testId}><small>{label}</small><strong>{value}</strong></div>
}
function sevClass(s: string) { return s === 'critical' ? 'red' : s === 'high' ? 'amber' : s === 'medium' ? 'blue' : '' }
export const _mockNote = mockEnabled
