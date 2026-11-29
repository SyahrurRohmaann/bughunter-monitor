import { useCallback, useEffect, useState } from 'react'
import { get, send } from '../api'

const columns = ['queued', 'active', 'blocked', 'completed', 'quarantined'] as const

export function Kanban() {
  const [targets, setTargets] = useState<any[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [reason, setReason] = useState('')
  const [quarantining, setQuarantining] = useState<string | null>(null)
  const [discovering, setDiscovering] = useState(false)

  const load = useCallback(async () => {
    setLoading(true); setError('')
    try {
      const r = await get('/api/targets?limit=200')
      setTargets(r.items)
    } catch (e: any) {
      setError(e.message)
    } finally {
      setLoading(false)
    }
  }, [])
  useEffect(() => { void load() }, [load])

  async function quarantine(t: any) {
    if (!confirm(`Karantina ${t.id}?`)) return
    try { await send(`/api/targets/${t.id}/quarantine`, 'POST', { reason: reason || 'operator quarantine' }); load() } catch (e: any) { alert(e.message) }
  }
  async function requeue(t: any) {
    try { await send(`/api/targets/${t.id}/requeue`, 'POST', { reset_attempts: false }); load() } catch (e: any) { alert(e.message) }
  }

  async function discoverRun() {
    if (!confirm('Jalankan triage discovery baru untuk kandidat target?')) return
    setDiscovering(true)
    try {
      await send('/api/targets/discover', 'POST', {})
      await load()
    } catch (e: any) {
      alert(e.message)
    } finally {
      setDiscovering(false)
    }
  }

  if (loading) return <div className="panel loading">Memuat…</div>
  if (error) return <div className="panel error">Gagal memuat target: {error}<br /><button className="button" onClick={load}>Coba lagi</button></div>
  if (targets.length === 0) return <div className="panel empty">Belum ada target.<br /><button className="button primary" onClick={load}>Muat ulang</button></div>
  return (
    <div>
      <div className="toolbar">
        <button className="button" onClick={() => void load()}>Muat ulang</button>
        <button className="button primary" onClick={() => void discoverRun()} disabled={discovering}>
          {discovering ? 'Refill…' : 'Refill Target'}
        </button>
      </div>
      <div className="kanban">
        {columns.map((col) => {
          const items = targets.filter((t) => t.status === col)
          return (
            <section key={col} className="kanban-col panel">
              <header><span className="kanban-title">{col.toUpperCase()}</span><span className="badge">{items.length}</span></header>
              <div className="kanban-body">
                {items.length === 0 && <div className="empty small">Tidak ada target di kolom ini.</div>}
                {items.map((t) => (
                  <article key={t.id} className="card kanban-card">
                    <div className="kanban-card-head"><strong className="mono">{t.id}</strong><span className={`badge ${statusClass(t.status)}`}>{t.status}</span></div>
                    {/* `targets` tidak punya kolom `host`; sumbernya `primary_host`
                        (queries.serialize_target). Scope penuh ada di `in_scope_hosts`. */}
                    <div className="mono dim small">{t.primary_host ?? '—'}</div>
                    <div className="small dim">scope: {scopeHosts(t)}</div>
                    <div className="small">Attempt {t.attempt_count ?? '—'}/{t.max_attempts ?? '—'}</div>
                    {t.quarantine_reason && <div className="small dim">{t.quarantine_reason}</div>}
                    <div className="kanban-actions">
                      {col !== 'quarantined' && <button className="button danger small-btn" onClick={() => quarantine(t)}>KARANTINA</button>}
                      {col === 'blocked' || col === 'quarantined' ? <button className="button small-btn" onClick={() => requeue(t)}>REQUEUE</button> : null}
                    </div>
                  </article>
                ))}
              </div>
            </section>
          )
        })}
      </div>
    </div>
  )
}
function statusClass(s: string) { return s === 'active' ? 'green' : s === 'blocked' ? 'amber' : s === 'completed' ? 'blue' : s === 'quarantined' ? 'red' : '' }
/** Tooltip scope: `in_scope_hosts` (JSON array dari API) — kosong = `—`. */
function scopeHosts(t: any): string {
  const hosts: string[] = Array.isArray(t.in_scope_hosts) ? t.in_scope_hosts : []
  return hosts.length ? hosts.join(', ') : '—'
}
