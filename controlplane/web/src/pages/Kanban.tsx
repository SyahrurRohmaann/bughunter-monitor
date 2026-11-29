import { useCallback, useEffect, useState } from 'react'
import { get, send } from '../api'
import { Modal } from '../components/ui'

const columns = ['queued', 'active', 'blocked', 'completed', 'quarantined'] as const

// CHECK constraint targets.platform (DDL 001/002/006). Feed discovery saat ini
// hanya menghasilkan kandidat bugcrowd (orchestrator/discovery.py: BOUNTYINDEX_URL
// + BTD_URL). Platform lain tetap tersedia untuk filter/manual edit target.
const PLATFORMS = ['hackerone', 'bugcrowd', 'yeswehack', 'intigriti', 'vdp', 'independent', 'internal'] as const
const FILTER_PLATFORMS = ['semua', ...PLATFORMS] as const

type ModelEntry = { provider_id: string; model_id: string; context_length?: number | null }
type Candidate = { slug: string; name?: string; platform?: string; primary_host?: string }

export function Kanban() {
  const [targets, setTargets] = useState<any[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [filterPlatform, setFilterPlatform] = useState<string>('semua')
  const [sort, setSort] = useState<'newest' | 'oldest' | 'id'>('newest')
  const [wizardOpen, setWizardOpen] = useState(false)
  const [editTarget, setEditTarget] = useState<any | null>(null)
  const [refilling, setRefilling] = useState(false)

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

  const grouped = useCallback((col: string) => {
    const needle = filterPlatform === 'semua' ? null : filterPlatform
    const items = targets.filter((t) => t.status === col && (!needle || t.platform === needle))
    const sorted = [...items]
    if (sort === 'id') sorted.sort((a, b) => String(a.id).localeCompare(String(b.id)))
    else if (sort === 'oldest') sorted.sort((a, b) => String(a.created_at).localeCompare(String(b.created_at)))
    else sorted.sort((a, b) => String(b.created_at).localeCompare(String(a.created_at)))
    return sorted
  }, [targets, filterPlatform, sort])

  async function quarantine(t: any) {
    if (!confirm(`Karantina ${t.id}?`)) return
    try { await send(`/api/targets/${t.id}/quarantine`, 'POST', { reason: 'operator quarantine' }); void load() } catch (e: any) { alert(e.message) }
  }
  async function requeue(t: any) {
    try { await send(`/api/targets/${t.id}/requeue`, 'POST', { reset_attempts: false }); void load() } catch (e: any) { alert(e.message) }
  }
  async function quickRefill() {
    setRefilling(true)
    try { await send('/api/targets/discover', 'POST', {}); void load() } catch (e: any) { alert(e.message) } finally { setRefilling(false) }
  }

  // Sorting/filtering murni di klien: API tidak punya endpoint reorder/delete
  // (04-api-spec.md #2-#7). Tombol ini mengatur urutan tampilan, bukan urutan
  // eksekusi orchestrator — tidak ada kolom `priority` di tabel targets.
  const move = (t: any, dir: -1 | 1) => {
    const col = grouped(t.status)
    const from = col.findIndex((x) => x.id === t.id)
    const to = from + dir
    if (from < 0 || to < 0 || to >= col.length) return
    const ordered = targets.slice()
    const a = ordered.findIndex((x) => x.id === col[from].id)
    const b = ordered.findIndex((x) => x.id === col[to].id)
    ;[ordered[a], ordered[b]] = [ordered[b], ordered[a]]
    setTargets(ordered)
  }

  return (
    <div>
      <div className="page-head">
        <div><div className="eyebrow mono">PIPELINE TARGETS</div><h1>Targets</h1><p>Kelola target, temukan kandidat baru, dan pantau status audit.</p></div>
        <button className="button primary" onClick={() => setWizardOpen(true)}>+ Cari Target</button>
      </div>
      <div className="toolbar">
        <button className="button" onClick={() => void load()}>Muat ulang</button>
        <button className="button primary" disabled={refilling} onClick={() => void quickRefill()}>{refilling ? 'Refill…' : 'Refill Target'}</button>
        <select className="select" aria-label="Filter platform" value={filterPlatform} onChange={(e) => setFilterPlatform(e.target.value)}>
          {FILTER_PLATFORMS.map((p) => <option key={p} value={p}>{p === 'semua' ? 'semua platform' : p}</option>)}
        </select>
        <select className="select" aria-label="Urutan" value={sort} onChange={(e) => setSort(e.target.value as typeof sort)}>
          <option value="newest">terbaru dulu</option>
          <option value="oldest">terlama dulu</option>
          <option value="id">berdasarkan ID</option>
        </select>
        <span className="dim small">Urutan/filter hanya tampilan — belum ada endpoint reorder di API.</span>
      </div>
      <div className="kanban">
        {columns.map((col) => {
          const items = grouped(col)
          return (
            <section key={col} className="kanban-col panel">
              <header><span className="kanban-title">{col.toUpperCase()}</span><span className="badge">{items.length}</span></header>
              <div className="kanban-body">
                {items.length === 0 && <div className="empty small">Tidak ada target di kolom ini.</div>}
                {items.map((t) => (
                  <article key={t.id} className="card kanban-card">
                    <div className="kanban-card-head"><strong className="mono">{t.id}</strong><span className={`badge ${statusClass(t.status)}`}>{t.status}</span></div>
                    <div className="mono dim small">{t.primary_host ?? '—'}</div>
                    <div className="small dim">{t.platform ?? '—'} · scope: {scopeHosts(t)}</div>
                    <div className="small">Attempt {t.attempt_count ?? '—'}/{t.max_attempts ?? '—'}</div>
                    {t.quarantine_reason && <div className="small dim">{t.quarantine_reason}</div>}
                    <div className="kanban-actions">
                      <button className="button small-btn" title="Naik" aria-label={`Naikkan ${t.id}`} onClick={() => move(t, -1)}>↑</button>
                      <button className="button small-btn" title="Turun" aria-label={`Turunkan ${t.id}`} onClick={() => move(t, 1)}>↓</button>
                      <button className="button small-btn" onClick={() => setEditTarget(t)}>EDIT</button>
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
      {wizardOpen && <FindWizard onClose={() => setWizardOpen(false)} onDone={() => { setWizardOpen(false); void load() }} />}
      {editTarget && <EditTarget target={editTarget} onClose={() => setEditTarget(null)} onDone={() => { setEditTarget(null); void load() }} />}
    </div>
  )
}

/** Wizard: model terdaftar + platform + jumlah → discover → ranked candidates → import. */
function FindWizard({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const [models, setModels] = useState<ModelEntry[]>([])
  const [modelKey, setModelKey] = useState('')
  const [platform, setPlatform] = useState<string>('bugcrowd')
  const [count, setCount] = useState(5)
  const [loadingModels, setLoadingModels] = useState(true)
  const [modelsError, setModelsError] = useState('')
  const [busy, setBusy] = useState(false)
  const [steps, setSteps] = useState<string[]>([])
  const [error, setError] = useState('')

  useEffect(() => {
    let alive = true
    Promise.all([get('/api/models?limit=200'), get('/api/settings/roles')])
      .then(([m, r]) => {
        if (!alive) return
        const items: ModelEntry[] = m.items ?? []
        setModels(items)
        const triage = (r.items ?? []).find((x: any) => x.role === 'triage')
        const preferred = triage?.provider_id && triage?.model_id
          ? `${triage.provider_id}|${triage.model_id}` : ''
        setModelKey(preferred && items.some((x) => `${x.provider_id}|${x.model_id}` === preferred)
          ? preferred : (items[0] ? `${items[0].provider_id}|${items[0].model_id}` : ''))
      })
      .catch((e: any) => { if (alive) setModelsError(e.message) })
      .finally(() => { if (alive) setLoadingModels(false) })
    return () => { alive = false }
  }, [])

  const canSubmit = modelKey !== '' && count >= 1 && count <= 50 && !busy

  async function run() {
    setBusy(true); setError(''); setSteps([])
    const log = (s: string) => setSteps((prev) => [...prev, s])
    try {
      const disc = await send<any>('/api/targets/discover', 'POST', { probe_limit: Math.max(12, count) })
      log(`Discovery ${disc.run_id}: +${disc.added} kandidat, sumber ${disc.sources_ok?.length ?? 0}, probe ${JSON.stringify(disc.probe ?? {})}`)
      if (disc.added === 0) log('Tidak ada kandidat baru dari feed. Mencoba kandidat yang sudah ada…')
      log('Mengambil kandidat terperingkat…')
      const ranked = await get<any>('/api/targets/candidates?limit=100')
      // Feed discovery hari ini hanya menghasilkan kandidat bugcrowd. Bila
      // operator memilih platform lain, filter ketat → 0 dan dijelaskan, bukan
      // diam-diam mengimpor target platform lain.
      const pool: Candidate[] = platform === 'bugcrowd'
        ? (ranked.items ?? [])
        : (ranked.items ?? []).filter((c: Candidate) => c.platform === platform)
      log(`Kandidat tersedia untuk platform ${platform}: ${pool.length}`)
      if (pool.length === 0) { log(`Selesai — tidak ada kandidat ${platform} yang bisa diimpor. Feed saat ini hanya bugcrowd.`); return }
      let imported = 0
      for (const c of pool.slice(0, count)) {
        try {
          await send(`/api/targets/candidates/${encodeURIComponent(c.slug)}/import`, 'POST')
          imported++
          log(`✓ Diimpor: ${c.slug}`)
        } catch (e: any) {
          log(`✗ Gagal ${c.slug}: ${e.message}`)
        }
      }
      log(`Selesai — ${imported} target ditambahkan.`)
      setTimeout(onDone, 600)
    } catch (e: any) {
      setError(e?.message || 'Discovery gagal')
      log(`Gagal: ${e?.message || 'unknown'}`)
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal title="Cari Target" onClose={busy ? () => {} : onClose}>
      <p className="dim small">Pilih model terdaftar, platform, dan jumlah target. Discovery + triage dijalankan server; kandidat terperingkat diimpor satu per satu dan progresnya tampil di bawah. Model dipakai untuk konteks triage sesuai role <span className="mono">triage</span> di Settings — endpoint discover tidak menerima model_id.</p>
      <label className="form-label">Model terdaftar</label>
      {loadingModels ? <div className="small">Memuat model…</div> : modelsError ? <div className="error small">{modelsError}</div> : (
        <select className="select" value={modelKey} onChange={(e) => setModelKey(e.target.value)} disabled={busy}>
          {models.length === 0 && <option value="">Tidak ada model terdaftar — tambahkan di Settings</option>}
          {models.map((m) => <option key={`${m.provider_id}|${m.model_id}`} value={`${m.provider_id}|${m.model_id}`}>{m.model_id} · {m.provider_id}</option>)}
        </select>
      )}
      <label className="form-label">Platform</label>
      <select className="select" value={platform} onChange={(e) => setPlatform(e.target.value)} disabled={busy}>
        <option value="bugcrowd">bugcrowd (feed discovery)</option>
        <option value="hackerone">hackerone (onhacker)</option>
        <option value="yeswehack">yeswehack</option>
        <option value="intigriti">intigriti</option>
        <option value="vdp">vdp</option>
        <option value="independent">independent</option>
        <option value="internal">internal</option>
      </select>
      <p className="dim small">Catatan: feed discovery saat ini hanya menghasilkan kandidat bugcrowd. Platform lain tetap bisa dipilih, tetapi hasil feed tetap difilter ke bugcrowd sampai sumber feed ditambah.</p>
      <label className="form-label">Jumlah target</label>
      <input className="input" type="number" min={1} max={50} value={count} onChange={(e) => setCount(Number(e.target.value))} disabled={busy} />
      {error && <p className="error small">{error}</p>}
      {steps.length > 0 && <div className="wizard-progress">{steps.map((s, i) => <div key={i} className="small mono">{s}</div>)}</div>}
      <div className="drawer-actions">
        <button className="button primary" disabled={!canSubmit} onClick={() => void run()}>{busy ? 'Memproses…' : 'Cari & Tambahkan'}</button>
        <button className="button" disabled={busy} onClick={onClose}>Batal</button>
      </div>
    </Modal>
  )
}

function EditTarget({ target, onClose, onDone }: { target: any; onClose: () => void; onDone: () => void }) {
  const [scope, setScope] = useState(scopeHostsRaw(target).join('\n'))
  const [maxAttempts, setMaxAttempts] = useState(Number(target.max_attempts ?? 3))
  const [note, setNote] = useState(String(target.login_gate_note ?? ''))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function save() {
    setBusy(true); setError('')
    try {
      await send(`/api/targets/${target.id}`, 'PATCH', {
        in_scope_hosts: scope.split('\n').map((s) => s.trim()).filter(Boolean),
        max_attempts: maxAttempts,
        login_gate_note: note || null,
      })
      onDone()
    } catch (e: any) { setError(e.message) } finally { setBusy(false) }
  }
  return (
    <Modal title={`Edit target · ${target.id}`} onClose={onClose}>
      <p className="dim small">Perubahan tersimpan lewat PATCH /api/targets · berlaku untuk run berikutnya. Hapus/reorder permanen belum tersedia di API.</p>
      <label className="form-label">Host dalam scope (satu per baris)</label>
      <textarea className="input mono" rows={5} value={scope} onChange={(e) => setScope(e.target.value)} disabled={busy} />
      <label className="form-label">Maksimum attempt</label>
      <input className="input" type="number" min={1} value={maxAttempts} onChange={(e) => setMaxAttempts(Number(e.target.value))} disabled={busy} />
      <label className="form-label">Catatan gate login</label>
      <input className="input" value={note} onChange={(e) => setNote(e.target.value)} disabled={busy} />
      {error && <p className="error small">{error}</p>}
      <div className="drawer-actions"><button className="button primary" disabled={busy} onClick={() => void save()}>{busy ? 'Menyimpan…' : 'Simpan'}</button><button className="button" disabled={busy} onClick={onClose}>Batal</button></div>
    </Modal>
  )
}

function scopeHostsRaw(t: any): string[] {
  return Array.isArray(t.in_scope_hosts) ? t.in_scope_hosts : []
}
function statusClass(s: string) { return s === 'active' ? 'green' : s === 'blocked' ? 'amber' : s === 'completed' ? 'blue' : s === 'quarantined' ? 'red' : '' }
function scopeHosts(t: any): string {
  const hosts = scopeHostsRaw(t)
  return hosts.length ? hosts.join(', ') : '—'
}
