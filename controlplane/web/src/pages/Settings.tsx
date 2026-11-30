import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { get, send, ApiError } from '../api'
import { Badge, EmptyState, ErrorState, Loading, Modal } from '../components/ui'

const ROLES = ['worker', 'verifier', 'judge', 'triage'] as const

type Provider = { id: string; name: string; base_url: string; api_mode: string; enabled: number }
type Model = { provider_id: string; model_id: string; context_length: number | null }
type RoleRow = {
  role: string; provider_id: string | null; model_id: string | null
  temperature: number | null; max_steps: number | null
  context_compact_ratio: number | null; context_length: number | null
  applies_to: string
}

export function Settings() {
  const [providers, setProviders] = useState<Provider[]>([])
  const [roles, setRoles] = useState<RoleRow[]>([])
  const [models, setModels] = useState<Model[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [form, setForm] = useState({ name: '', base_url: '', api_key: '', api_mode: 'chat_completions' })
  const [roleForm, setRoleForm] = useState({ role: 'worker' as string, provider_id: '', model_id: '', temperature: 0.2, max_steps: 60, context_compact_ratio: 0.8 })
  const [testOut, setTestOut] = useState<{ id: string; result: any } | null>(null)
  const [alertBox, setAlertBox] = useState<{ title: string; message: string; code?: string } | null>(null)
  const judgeRule = 'Hakim wajib memakai provider berbeda dari worker (rule independensi).'
  const [pwForm, setPwForm] = useState({ old: '', new: '', confirm: '' })
  const [pwError, setPwError] = useState('')
  const [pwOk, setPwOk] = useState('')
  const [pwBusy, setPwBusy] = useState(false)
  // N21: refresh realtime tanpa tombol muat ulang — polling ringan tiap 4 dtk.
  const [live, setLive] = useState(true)
  const firstLoad = useRef(true)

  const refresh = useCallback((silent: boolean) => {
    if (!silent) { setLoading(true) }
    setError('')
    Promise.all([get('/api/providers?limit=100'), get('/api/settings/roles'), get('/api/models?limit=500')])
      .then(([p, r, m]) => { setProviders(p.items); setRoles(r.items); setModels(m.items) })
      .catch((e) => { if (!silent) setError(e.message) })
      .finally(() => { if (!silent) setLoading(false) })
  }, [])
  useEffect(() => { refresh(false) }, [refresh])
  useEffect(() => {
    if (!live) return
    const id = setInterval(() => refresh(true), 4000)
    return () => clearInterval(id)
  }, [live, refresh])

  // Saat role dipilih, prefill dari konfigurasi tersimpan role itu (dropdown
  // provider/model di bawah langsung menampilkan nilai yang aktif).
  useEffect(() => {
    if (firstLoad.current) { firstLoad.current = false }
    const row = roles.find((r) => r.role === roleForm.role)
    if (row) {
      setRoleForm((f) => ({
        ...f,
        provider_id: row.provider_id ?? '',
        model_id: row.model_id ?? '',
        temperature: row.temperature ?? 0.2,
        max_steps: row.max_steps ?? 60,
        context_compact_ratio: row.context_compact_ratio ?? 0.8,
      }))
    }
    // roleForm.role sengaja jadi pemicu; providers/models diambil dari state lain.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [roleForm.role, roles])

  const modelsForProvider = useMemo(
    () => models.filter((m) => m.provider_id === roleForm.provider_id),
    [models, roleForm.provider_id])
  const selectedModel = modelsForProvider.find((m) => m.model_id === roleForm.model_id)
  const contextLength = selectedModel?.context_length ?? null
  const compactLimit = contextLength ? Math.floor(contextLength * roleForm.context_compact_ratio) : null

  async function addProvider(e: React.FormEvent) {
    e.preventDefault()
    try { await send('/api/providers', 'POST', form); setForm({ name: '', base_url: '', api_key: '', api_mode: 'chat_completions' }); refresh(false) } catch (err: any) { setAlertBox({ title: 'Gagal menambah provider', message: err instanceof ApiError ? err.message : String(err?.message ?? err), code: err instanceof ApiError ? err.code : undefined }) }
  }
  async function patchRole() {
    try {
      await send(`/api/settings/roles/${roleForm.role}`, 'PATCH', { provider_id: roleForm.provider_id, model_id: roleForm.model_id, temperature: roleForm.temperature, max_steps: roleForm.max_steps, context_compact_ratio: roleForm.context_compact_ratio })
      setAlertBox(null)
      refresh(true)
    } catch (err: any) {
      const e = err instanceof ApiError ? err : new ApiError(String(err?.message ?? err))
      setAlertBox(e.code === 'judge_lane_conflict'
        ? { title: 'Rule independensi judge', message: `${e.message} — Pemilihan model berbeda masih dibutuhkan ADALAH provider berbeda. Pilih provider lain untuk judge.`, code: e.code ?? '' }
        : { title: 'Gagal menyimpan role', message: e.message, code: e.code ?? '' })
    }
  }
  async function testProvider(id: string) { try { setTestOut({ id, result: await send(`/api/providers/${id}/test`, 'POST') }); refresh(true) } catch (err: any) { setTestOut({ id, result: { error: err.message } }) } }
  async function removeProvider(id: string, name: string) { if (!confirm(`Hapus provider ${name}?`)) return; try { await send(`/api/providers/${id}`, 'DELETE'); refresh(false) } catch (err: any) { setAlertBox({ title: 'Gagal menghapus provider', message: err instanceof ApiError ? err.message : String(err?.message ?? err), code: err instanceof ApiError ? err.code : undefined }) } }

  async function changePassword(e: React.FormEvent) {
    e.preventDefault()
    setPwError(''); setPwOk('')
    if (pwForm.new !== pwForm.confirm) { setPwError('Konfirmasi password tidak sama.'); return }
    setPwBusy(true)
    try {
      await send('/api/auth/password', 'POST', { old_password: pwForm.old, new_password: pwForm.new })
      setPwOk('Password berhasil diganti.')
      setPwForm({ old: '', new: '', confirm: '' })
    } catch (err: any) {
      const e = err instanceof ApiError ? err : new ApiError(String(err?.message ?? err))
      setPwError(e.code === 'wrong_old_password' ? 'Password lama salah.'
        : e.code === 'weak_password' ? 'Password baru minimal 8 karakter.'
        : e.message)
    } finally { setPwBusy(false) }
  }

  if (loading) return <Loading />
  if (error) return <ErrorState message={error} onRetry={() => refresh(false)} />
  return <div>
    {alertBox && <Modal title={alertBox.title} tone="error" onClose={() => setAlertBox(null)}>
      <div>
        <p>{alertBox.message}</p>
        {alertBox.code && <div className="dim small mono">code: {alertBox.code}</div>}
      </div>
    </Modal>}
    <div className="page-head">
      <div><div className="eyebrow mono">KONFIGURASI</div><h1>Settings</h1><p>Provider, model, dan pemetaan role. <span className="live-badge" data-live={live}>Realtime {live ? 'aktif' : 'jeda'}</span></p></div>
      <label className="live-toggle"><input type="checkbox" checked={live} onChange={(e) => setLive(e.target.checked)} aria-label="Perbarui otomatis" /> Auto-refresh</label>
    </div>
    <div className="settings-grid">
      <section className="panel section">
        <div className="section-head"><div><div className="eyebrow mono">PROVIDERS</div><h2>Provider & model</h2></div><Badge tone="green">API key write-only</Badge></div>
        {providers.length === 0 ? <EmptyState>Belum ada provider.</EmptyState> : <div className="provider-list">{providers.map((p) => {
          const count = models.filter((m) => m.provider_id === p.id).length
          return <div className="card provider-row" key={p.id}><div><strong>{p.name}</strong><div className="dim small">{p.api_mode} · {p.base_url}</div><div className="mono small">API key: •••• · {count} model</div></div><div className="provider-actions"><Badge tone={p.enabled ? 'green' : ''}>{p.enabled ? 'Enabled' : 'Disabled'}</Badge><button className="button small-btn" onClick={() => testProvider(p.id)}>Test</button><button className="button danger small-btn" onClick={() => removeProvider(p.id, p.name)}>Hapus</button></div></div>
        })}</div>}
        <form className="form-grid" onSubmit={addProvider}><h3>Tambah provider</h3><input className="input" required placeholder="Nama" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /><input className="input" required placeholder="Base URL (https://…/v1)" value={form.base_url} onChange={(e) => setForm({ ...form, base_url: e.target.value })} /><input className="input" required type="password" placeholder="API key — ditulis sekali, tidak pernah ditampilkan" value={form.api_key} onChange={(e) => setForm({ ...form, api_key: e.target.value })} /><select className="select" value={form.api_mode} onChange={(e) => setForm({ ...form, api_mode: e.target.value })}><option value="chat_completions">Chat Completions</option><option value="responses">Responses</option></select><button className="button primary" type="submit">Simpan provider</button></form>
        {testOut && <div className="test-result"><h4>Test · {testOut.id.slice(0, 8)}…</h4><pre className="mono raw-box">{JSON.stringify(testOut.result, null, 2)}</pre></div>}
      </section>
      <section className="panel section">
        <div className="eyebrow mono">ROLE SETTINGS</div><h2>Provider & model per role</h2><p className="dim small">Perubahan berlaku untuk run berikutnya; run aktif memakai snapshot.</p>
        {roleForm.role === 'judge' && <p className="warn-line">{judgeRule}</p>}
        <div className="role-form">
          <label>Role<select className="select" value={roleForm.role} onChange={(e) => setRoleForm({ ...roleForm, role: e.target.value })}>{ROLES.map((r) => <option key={r} value={r}>{r.charAt(0).toUpperCase() + r.slice(1)}</option>)}</select></label>
          <label>Provider<select className="select" value={roleForm.provider_id} onChange={(e) => setRoleForm({ ...roleForm, provider_id: e.target.value, model_id: '' })}><option value="">Pilih provider</option>{providers.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
          <label>Model<select className="select" value={roleForm.model_id} onChange={(e) => setRoleForm({ ...roleForm, model_id: e.target.value })}><option value="">Pilih model</option>{modelsForProvider.map((m) => <option key={m.model_id} value={m.model_id}>{m.model_id}{m.context_length ? ` · ${m.context_length.toLocaleString('id-ID')} ctx` : ''}</option>)}</select></label>
          <label>Temperature<input className="input" type="number" step="0.1" min="0" max="2" value={roleForm.temperature} onChange={(e) => setRoleForm({ ...roleForm, temperature: Number(e.target.value) })} /></label>
          <label>Max steps<input className="input" type="number" min="1" value={roleForm.max_steps} onChange={(e) => setRoleForm({ ...roleForm, max_steps: Number(e.target.value) })} /></label>
          <label>Auto-compact ({Math.round(roleForm.context_compact_ratio * 100)}% context)
            <input className="input" type="range" min="0.1" max="1" step="0.05" value={roleForm.context_compact_ratio} onChange={(e) => setRoleForm({ ...roleForm, context_compact_ratio: Number(e.target.value) })} />
          </label>
          <div className="compact-preview">
            {contextLength
              ? <>Context window: <strong>{contextLength.toLocaleString('id-ID')}</strong> token · auto-compact pada <strong>{compactLimit?.toLocaleString('id-ID')}</strong> token</>
              : <span className="dim">Context window belum terdeteksi — jalankan Test pada provider untuk mengisi. Fallback env dipakai.</span>}
          </div>
          <button className="button primary" onClick={patchRole}>Simpan role</button>
        </div>
        <h3>Konfigurasi saat ini</h3>
        {roles.length === 0 ? <EmptyState>Belum ada konfigurasi role.</EmptyState> : <div className="table-scroll"><table className="table"><thead><tr><th>Role</th><th>Provider</th><th>Model</th><th>Temp</th><th>Steps</th><th>Context</th><th>Auto-compact</th><th>Berlaku</th></tr></thead><tbody>{roles.map((r) => {
          const p = providers.find((x) => x.id === r.provider_id)
          const ratio = r.context_compact_ratio ?? 0.8
          const limit = r.context_length ? Math.floor(r.context_length * ratio) : null
          return <tr key={r.role}><td>{r.role.charAt(0).toUpperCase() + r.role.slice(1)}</td><td className="mono">{p?.name ?? (r.provider_id ? r.provider_id.slice(0, 8) + '…' : '—')}</td><td className="mono">{r.model_id ?? '—'}</td><td>{r.temperature ?? '—'}</td><td>{r.max_steps ?? '—'}</td><td className="mono">{r.context_length ? r.context_length.toLocaleString('id-ID') : '—'}</td><td className="mono">{Math.round(ratio * 100)}%{limit ? ` (${limit.toLocaleString('id-ID')})` : ''}</td><td><Badge tone="blue">{r.applies_to}</Badge></td></tr>
        })}</tbody></table></div>}
      </section>
      <section className="panel section settings-full">
        <div className="eyebrow mono">PASSWORD</div><h2>Password operator</h2><p className="dim small">Ganti password login. Sesi/token yang ada tetap valid sampai logout/manual.</p>
        <form className="role-form" onSubmit={changePassword}><label>Password lama<input className="input" type="password" autoComplete="current-password" value={pwForm.old} onChange={(e) => setPwForm({ ...pwForm, old: e.target.value })} /></label><label>Password baru (min. 8 karakter)<input className="input" type="password" autoComplete="new-password" value={pwForm.new} onChange={(e) => setPwForm({ ...pwForm, new: e.target.value })} /></label><label>Konfirmasi password baru<input className="input" type="password" autoComplete="new-password" value={pwForm.confirm} onChange={(e) => setPwForm({ ...pwForm, confirm: e.target.value })} /></label>{pwError && <div className="error-text" role="alert">{pwError}</div>}{pwOk && <Badge tone="green">{pwOk}</Badge>}<button className="button primary" type="submit" disabled={pwBusy}>{pwBusy ? 'Memproses…' : 'Ganti password'}</button></form>
      </section>
    </div>
  </div>
}
