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
  const [manualOpen, setManualOpen] = useState(false)
  const [editTarget, setEditTarget] = useState<any | null>(null)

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
  async function move(t: any, dir: -1 | 1) {
    const list = grouped(t.status)
    const from = list.findIndex((x) => x.id === t.id)
    const to = from + dir
    if (from < 0 || to < 0 || to >= list.length) return
    const neighbor = list[to]
    const own = Number(t.priority ?? 100)
    const next = Number(neighbor.priority ?? 100)
    const priority = own === next ? own + (dir < 0 ? -25 : 25) : Math.round((own + next) / 2)
    try {
      await send(`/api/targets/${t.id}`, 'PATCH', { priority })
      await load()
    } catch (e: any) { alert(e.message) }
  }

  async function remove(t: any) {
    if (!confirm(`Hapus target ${t.id} secara permanen? Area, finding, gate, dan run terkait ikut terhapus.`)) return
    try {
      await send(`/api/targets/${t.id}`, 'DELETE')
      await load()
    } catch (e: any) { alert(e.message) }
  }

  return (
    <div>
      <div className="page-head">
        <div><div className="eyebrow mono">PIPELINE TARGETS</div><h1>Targets</h1><p>Kelola target, temukan kandidat baru, dan pantau status audit.</p></div>
        <div className="page-actions">
          <button className="button" onClick={() => setManualOpen(true)}>+ Tambah Manual</button>
          <button className="button primary" onClick={() => setWizardOpen(true)}>+ Cari Target</button>
        </div>
      </div>
      <div className="toolbar">
        <button className="icon-button refresh-btn" onClick={() => void load()} title="Muat ulang" aria-label="Muat ulang"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-2.64-6.36" /><polyline points="21 3 21 9 15 9" /></svg></button>
        <select className="select" aria-label="Filter platform" value={filterPlatform} onChange={(e) => setFilterPlatform(e.target.value)}>
          {FILTER_PLATFORMS.map((p) => <option key={p} value={p}>{p === 'semua' ? 'semua platform' : p}</option>)}
        </select>
        <select className="select" aria-label="Urutan" value={sort} onChange={(e) => setSort(e.target.value as typeof sort)}>
          <option value="newest">terbaru dulu</option>
          <option value="oldest">terlama dulu</option>
          <option value="id">berdasarkan ID</option>
        </select>
        <span className="dim small">↑/↓ mengubah prioritas eksekusi (tersimpan lewat PATCH), bukan hanya urutan tampilan.</span>
      </div>
      <div className="kanban">
        {columns.map((col) => {
          const items = grouped(col)
          return (
            <section key={col} className="kanban-col panel">
              <header><span className={`kanban-title ${statusClass(col)}`}>{col.toUpperCase()}</span><span className="kanban-count dim">{items.length}</span></header>
              <div className="kanban-body">
                {items.length === 0 && <div className="empty small">Tidak ada target di kolom ini.</div>}
                {items.map((t) => (
                  <article key={t.id} className="card kanban-card">
                    <div className="kanban-card-head"><strong className="kanban-name">{t.program_name ?? t.id}</strong></div>
                    <div className="kanban-host mono">{t.primary_host ?? '—'}</div>
                    <div className="kanban-meta">
                      <span className={`kanban-progress ${statusClass(t.status)}`}>{t.progress_pct != null ? `${t.progress_pct}%` : '—'}</span>
                      <span className="kanban-attempt dim">attempt {t.attempt_count ?? '—'}/{t.max_attempts ?? '—'}</span>
                    </div>
                    {t.pending_gate_id ? <span className="pill amber kanban-gate">GATE PENDING</span> : null}
                    {t.quarantine_reason ? <span className="pill red kanban-gate" title={t.quarantine_reason}>scope violation · exit 20</span> : null}
                    <div className="kanban-actions">
                      <button className="button small-btn" title="Naik" aria-label={`Naikkan ${t.id}`} onClick={() => move(t, -1)}>↑</button>
                      <button className="button small-btn" title="Turun" aria-label={`Turunkan ${t.id}`} onClick={() => move(t, 1)}>↓</button>
                      <button className="button small-btn" onClick={() => setEditTarget(t)}>EDIT</button>
                      <button className="button danger small-btn" onClick={() => remove(t)}>HAPUS</button>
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
      {manualOpen && <ManualTarget onClose={() => setManualOpen(false)} onDone={() => { setManualOpen(false); void load() }} />}
      {editTarget && <EditTarget target={editTarget} onClose={() => setEditTarget(null)} onDone={() => { setEditTarget(null); void load() }} />}
    </div>
  )
}

/** Form tambah target manual (POST /api/targets) — jalur pasti saat feed kosong. */
function ManualTarget({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const [form, setForm] = useState({
    id: '', program_name: '', platform: 'bugcrowd', asset_type: 'web',
    primary_host: '', in_scope_hosts: '', login_gate_note: '', max_attempts: 3,
  })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  function normalizeId(raw: string): string {
    return raw.trim().toLowerCase().replace(/[^a-z0-9-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 63)
  }
  const hosts = form.in_scope_hosts.split('\n').map((s) => s.trim()).filter(Boolean)
  const valid = form.id.trim() !== '' && /^[a-z0-9][a-z0-9-]{1,62}$/.test(form.id.trim())
    && form.program_name.trim() !== '' && form.primary_host.trim() !== '' && hosts.length > 0 && !busy

  async function submit() {
    setBusy(true); setError('')
    try {
      await send('/api/targets', 'POST', {
        id: form.id.trim(), program_name: form.program_name.trim(), platform: form.platform,
        asset_type: form.asset_type, primary_host: form.primary_host.trim(),
        in_scope_hosts: hosts, login_required: false,
        login_gate_note: form.login_gate_note.trim() || null, max_attempts: form.max_attempts,
      })
      onDone()
    } catch (e: any) { setError(e.message || 'Gagal menambah target') } finally { setBusy(false) }
  }

  return (
    <Modal title="Tambah target manual" onClose={onClose}>
      <p className="dim small">Masukkan target langsung tanpa feed discovery. ID harus huruf kecil/angka/strip (≥2 karakter), host dalam scope satu per baris.</p>
      <label className="form-label">ID target</label>
      <input className="input mono" value={form.id} placeholder="mis. acme-web" disabled={busy}
        onChange={(e) => setForm({ ...form, id: normalizeId(e.target.value) })} />
      {form.id && !/^[a-z0-9][a-z0-9-]{1,62}$/.test(form.id) && <p className="error small">ID minimal 2 karakter, hanya huruf kecil, angka, dan strip.</p>}
      <label className="form-label">Nama program</label>
      <input className="input" value={form.program_name} placeholder="mis. Acme Bug Bounty" disabled={busy}
        onChange={(e) => setForm({ ...form, program_name: e.target.value })} />
      <div className="form-row">
        <div><label className="form-label">Platform</label>
          <select className="select" value={form.platform} disabled={busy} onChange={(e) => setForm({ ...form, platform: e.target.value })}>
            {PLATFORMS.map((p) => <option key={p} value={p}>{p}</option>)}
          </select></div>
        <div><label className="form-label">Tipe aset</label>
          <select className="select" value={form.asset_type} disabled={busy} onChange={(e) => setForm({ ...form, asset_type: e.target.value })}>
            {['web', 'api', 'mobile', 'cidr', 'binary'].map((a) => <option key={a} value={a}>{a}</option>)}
          </select></div>
      </div>
      <label className="form-label">Primary host</label>
      <input className="input mono" value={form.primary_host} placeholder="app.example.com" disabled={busy}
        onChange={(e) => setForm({ ...form, primary_host: e.target.value })} />
      <label className="form-label">Host dalam scope (satu per baris)</label>
      <textarea className="input mono" rows={4} value={form.in_scope_hosts} placeholder="app.example.com&#10;*.example.com" disabled={busy}
        onChange={(e) => setForm({ ...form, in_scope_hosts: e.target.value })} />
      <label className="form-label">Catatan gate login (opsional)</label>
      <input className="input" value={form.login_gate_note} disabled={busy}
        onChange={(e) => setForm({ ...form, login_gate_note: e.target.value })} />
      <label className="form-label">Maksimum attempt</label>
      <input className="input" type="number" min={1} value={form.max_attempts} disabled={busy}
        onChange={(e) => setForm({ ...form, max_attempts: Number(e.target.value) })} />
      {error && <p className="error small">{error}</p>}
      <div className="drawer-actions">
        <button className="button primary" disabled={!valid} onClick={() => void submit()}>{busy ? 'Menyimpan…' : 'Tambah target'}</button>
        <button className="button" disabled={busy} onClick={onClose}>Batal</button>
      </div>
    </Modal>
  )
}

/** Wizard: model terdaftar + platform + kategori + jumlah → discover → ranked candidates → import. */
function FindWizard({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const [models, setModels] = useState<ModelEntry[]>([])
  const [modelKey, setModelKey] = useState('')
  const [platform, setPlatform] = useState<string>('bugcrowd')
  const [category, setCategory] = useState<string>('')
  const [promptCategories, setPromptCategories] = useState<string[]>([])
  const [count, setCount] = useState(5)
  const [loadingModels, setLoadingModels] = useState(true)
  const [modelsError, setModelsError] = useState('')
  const [busy, setBusy] = useState(false)
  const [steps, setSteps] = useState<string[]>([])
  const [error, setError] = useState('')

  useEffect(() => {
    let alive = true
    Promise.all([get('/api/models?limit=200'), get('/api/settings/roles'), get('/api/discovery/prompts')])
      .then(([m, r, p]) => {
        if (!alive) return
        const items: ModelEntry[] = m.items ?? []
        setModels(items)
        const triage = (r.items ?? []).find((x: any) => x.role === 'triage')
        const preferred = triage?.provider_id && triage?.model_id
          ? `${triage.provider_id}|${triage.model_id}` : ''
        setModelKey(preferred && items.some((x) => `${x.provider_id}|${x.model_id}` === preferred)
          ? preferred : (items[0] ? `${items[0].provider_id}|${items[0].model_id}` : ''))
        // N17: kategori dari blok prompt yang terdaftar (boleh kosong).
        setPromptCategories(p.categories ?? [])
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
      const [provider_id, model_id] = modelKey.split('|')
      log(`Model ${model_id} · platform ${platform}${category ? ` · kategori ${category}` : ''} · jumlah ${count}`)
      const disc = await send<any>('/api/targets/discover', 'POST', {
        probe_limit: Math.max(12, count), provider_id, model_id, platform,
        ...(category ? { category } : {}),
      })
      log(`Discovery ${disc.run_id}: +${disc.added} kandidat, sumber ${disc.sources_ok?.length ?? 0}, probe ${JSON.stringify(disc.probe ?? {})}`)
      if (disc.llm?.skipped) {
        log(`LLM triage dilewati (${disc.llm.skipped}) — jalur feed saja.`)
      } else if (disc.llm) {
        log(`LLM triage: +${disc.llm.added} kandidat, ${disc.llm.rejected_scope ?? 0} ditolak scope.`)
      }
      if (disc.added === 0) log('Tidak ada kandidat baru dari feed. Mencoba kandidat yang sudah ada…')
      log('Mengambil kandidat terperingkat…')
      const ranked = await get<any>('/api/targets/candidates?limit=200')
      const wanted = platform === 'bugcrowd'
        ? (ranked.items ?? []).filter((c: Candidate) => (c.platform ?? 'bugcrowd') === 'bugcrowd')
        : (ranked.items ?? []).filter((c: Candidate) => c.platform === platform)
      log(`Kandidat tersedia untuk platform ${platform}: ${wanted.length}`)
      if (wanted.length === 0) {
        log(`Selesai — tidak ada kandidat ${platform}. Feed publik belum menghasilkan kandidat; gunakan "+ Tambah Manual" untuk target tertentu.`)
        return
      }
      let imported = 0
      let gagal = 0
      // N41g: kandidat gagal import dilewati otomatis, lanjut ke berikutnya
      // sampai pool habis ATAU kuota `count` terpenuhi.
      for (const c of wanted) {
        if (imported >= count) break
        try {
          await send(`/api/targets/candidates/${encodeURIComponent(c.slug)}/import`, 'POST')
          imported++
          log(`✓ Diimpor: ${c.slug}`)
        } catch (e: any) {
          gagal++
          log(`✗ Dilewati ${c.slug}: ${e.message} — lanjut ke berikutnya…`)
        }
      }
      log(gagal > 0
        ? `Selesai — ${imported} target ditambahkan, ${gagal} kandidat gagal dilewati.`
        : `Selesai — ${imported} target ditambahkan.`)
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
      <p className="dim small">Pilih model terdaftar, platform, dan jumlah target. Discovery + triage dijalankan server; kandidat terperingkat diimpor satu per satu dan progresnya tampil di bawah. Pilihan model/platform dicatat pada riwayat discovery untuk audit.</p>
      <label className="form-label">Model terdaftar</label>
      {loadingModels ? <div className="small">Memuat model…</div> : modelsError ? <div className="error small">{modelsError}</div> : (
        <select className="select" value={modelKey} onChange={(e) => setModelKey(e.target.value)} disabled={busy}>
          {models.length === 0 && <option value="">Tidak ada model terdaftar — tambahkan di Settings</option>}
          {models.map((m) => <option key={`${m.provider_id}|${m.model_id}`} value={`${m.provider_id}|${m.model_id}`}>{m.model_id} · {m.provider_id}</option>)}
        </select>
      )}
      <label className="form-label">Platform</label>
      <select className="select" value={platform} onChange={(e) => setPlatform(e.target.value)} disabled={busy}>
        <option value="bugcrowd">bugcrowd (feed publik)</option>
        <option value="hackerone">hackerone (feed publik)</option>
        <option value="intigriti">intigriti (feed publik)</option>
        <option value="yeswehack">yeswehack (feed publik)</option>
        <option value="independent">independent (feed publik)</option>
        <option value="vdp">vdp</option>
        <option value="internal">internal</option>
      </select>
      <p className="dim small">Discovery mengambil feed publik di internet (bountyindex + bounty-targets-data / repo GitHub publik) lalu memprobe halaman program, diikuti LLM triage bila model terdaftar. Platform vdp/internal tanpa feed otomatis — gunakan "+ Tambah Manual".</p>
      <label className="form-label">Kategori (opsional — mengisi hint prompt discovery)</label>
      {promptCategories.length > 0 ? (
        <select className="select" value={category} onChange={(e) => setCategory(e.target.value)} disabled={busy} aria-label="Kategori target">
          <option value="">(tanpa kategori — universal saja)</option>
          {promptCategories.map((c) => <option key={c} value={c}>{c}</option>)}
        </select>
      ) : (
        <input className="input" type="text" value={category} placeholder="mis. web / api / mobile" onChange={(e) => setCategory(e.target.value)} disabled={busy} aria-label="Kategori target" />
      )}
      <p className="dim small">Kategori memilih blok hint khusus di prompt LLM triage. Kategori tanpa blok tetap diterima (fallback universal).</p>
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
      <p className="dim small">Perubahan tersimpan lewat PATCH /api/targets · berlaku untuk run berikutnya. Gunakan HAPUS pada kartu untuk menghapus target permanen (ditolak kalau aktif, punya run berjalan, atau memiliki event). ↑/↓ mengubah prioritas eksekusi.</p>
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
function statusClass(s: string) { return s === 'active' ? 'green' : s === 'blocked' ? 'amber' : s === 'completed' ? 'green' : s === 'quarantined' ? 'red' : '' }
