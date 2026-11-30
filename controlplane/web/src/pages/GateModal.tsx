import { useCallback, useEffect, useMemo, useState } from 'react'
import { get, send } from '../api'
import { Badge, EmptyState, ErrorState, Loading, Modal } from '../components/ui'

/**
 * Halaman #/gate — human-in-the-loop. Backend: gate.py.
 * Resolve POST {decision, resolution_data}; status `pending` final setelahnya
 * (resolve kedua = 409 already_resolved), sehingga daftar wajib di-refresh.
 */

/**
 * Nilai di `context_data` yang tidak boleh tampil di layar. gate.py sudah
 * meredaksi kunci tertentu menjadi `<secret_ref-required>`; klien mengunci
 * lapis kedua karena context dari worker adalah data tidak tepercaya.
 */
const SECRET_KEYS = [
  'password', 'passwd', 'token', 'access_token', 'refresh_token', 'session', 'session_id',
  'cookie', 'set-cookie', 'authorization', 'api_key', 'apikey', 'secret', 'client_secret',
  'credential', 'private_key', 'csrf', 'csrf_token', 'otp', 'totp', 'captcha_token',
]

export function isSensitiveKey(key: string): boolean {
  const k = key.toLowerCase().replace(/[\s-]+/g, '_')
  return SECRET_KEYS.some((secret) => k === secret || k.endsWith(`_${secret}`))
}

/** Mask utuh untuk kunci rahasia, potongan 4 karakter untuk string lain. */
export function maskValue(key: string, value: unknown): string {
  if (value == null) return '—'
  if (isSensitiveKey(key)) return '••••••••'
  if (typeof value === 'string') return value.length > 4 ? `${value.slice(0, 4)}${'•'.repeat(Math.max(4, value.length - 4))}` : '••••'
  return String(value)
}

/** Template per gate_name — semua field bisa diedit sebelum dikirim. */
const TEMPLATES: Record<string, Record<string, unknown>> = {
  registration_captcha: { token: '' },
  exploit_verification: { verified_by: 'operator', notes: '' },
  scope_expansion: { requested_hosts: [], approved: true },
}

export function Gate() {
  const [items, setItems] = useState<any[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [openId, setOpenId] = useState<string | null>(null)

  const load = useCallback(() => {
    setLoading(true); setError('')
    return get('/api/gate/approvals?status=pending&limit=200')
      .then((r) => setItems(r.items ?? []))
      .catch((e: any) => setError(e.message))
      .finally(() => setLoading(false))
  }, [])
  useEffect(() => { void load() }, [load])

  const open = items.find((i) => i.id === openId)
  return (
    <div>
      <div className="page-head"><div><div className="eyebrow mono">HUMAN-IN-THE-LOOP</div><h1>Gate approvals</h1><p>Persetujuan operator untuk gate yang menunggu keputusan.</p></div><button className="icon-button refresh-btn" onClick={() => void load()} title="Muat ulang" aria-label="Muat ulang"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-2.64-6.36" /><polyline points="21 3 21 9 15 9" /></svg></button></div>
      {loading && items.length === 0 && <Loading />}
      {!loading && error && <ErrorState message={error} onRetry={() => void load()} />}
      {!error && !loading && items.length === 0 && <EmptyState>Belum ada gate pending</EmptyState>}
      {!error && items.length > 0 && (
        <div className="table-scroll">
        <table className="table">
          <thead><tr><th>ID</th><th>Target</th><th>Gate</th><th>Aksi</th><th>Dibuat</th><th></th></tr></thead>
          <tbody>{items.map((g) => (
            <tr key={g.id} data-gate-id={g.id}><td className="mono">{g.id.slice(0, 8)}…</td><td className="mono">{g.target_id}</td><td><Badge tone="amber">{g.gate_name}</Badge></td><td>{g.required_action}</td><td className="mono dim">{g.created_at}</td><td><button className="button primary" onClick={() => setOpenId(g.id)}>RESOLVE</button></td></tr>
          ))}</tbody>
        </table>
        </div>
      )}
      {open && (
        <ResolveModal
          key={open.id}
          gate={open}
          onClose={() => setOpenId(null)}
          onDone={() => { setOpenId(null); void load() }}
        />
      )}
    </div>
  )
}

function ResolveModal({ gate, onClose, onDone }: { gate: any; onClose: () => void; onDone: () => void }) {
  const [decision, setDecision] = useState<'approved' | 'rejected'>('approved')
  const [resolution, setResolution] = useState(() => JSON.stringify(TEMPLATES[gate.gate_name] ?? {}, null, 2))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const context = useMemo(() => maskContext(gate.context_data), [gate.context_data])
  const hidden = useMemo(() => hiddenKeys(gate.context_data), [gate.context_data])
  const resolutionValid = useMemo(() => parseObject(resolution) !== undefined, [resolution])

  async function resolve() {
    const data = parseObject(resolution)
    if (data === undefined) { setError('Resolution data harus objek JSON yang valid.'); return }
    setBusy(true); setError('')
    try {
      await send(`/api/gate/approvals/${gate.id}/resolve`, 'POST', { decision, resolution_data: data })
      onDone()
    } catch (e: any) {
      setError(e?.message || 'Resolve gagal')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal title={`Resolve gate · ${gate.gate_name}`} onClose={onClose}>
      <div className="kv-list">
        <div><dt>Target</dt><dd className="mono">{gate.target_id}</dd></div>
        <div><dt>Aksi wajib</dt><dd>{gate.required_action}</dd></div>
      </div>
      <h4>Konteks (field sensitif di-mask)</h4>
      {hidden.length > 0 && <p className="dim small">{hidden.length} field rahasia disamarkan: {hidden.join(', ')}</p>}
      <pre className="mono raw-box" data-testid="gate-context">{JSON.stringify(context, null, 2)}</pre>
      <label className="form-label">Keputusan</label>
      <div className="segmented"><button className={decision === 'approved' ? 'active' : ''} onClick={() => setDecision('approved')}>APPROVE</button><button className={decision === 'rejected' ? 'active' : ''} onClick={() => setDecision('rejected')}>REJECT</button></div>
      <label className="form-label">Resolution data (JSON)</label>
      <textarea className="input mono" rows={6} value={resolution} onChange={(e) => setResolution(e.target.value)} aria-invalid={!resolutionValid} />
      {!resolutionValid && <p className="error small">JSON tidak valid — resolve dinonaktifkan.</p>}
      {error && <p className="error small">{error}</p>}
      <div className="drawer-actions"><button className="button primary" disabled={busy || !resolutionValid} onClick={() => void resolve()}>{busy ? 'Mengerjakan…' : 'Simpan keputusan'}</button><button className="button" onClick={onClose}>Batal</button></div>
    </Modal>
  )
}

function parseObject(text: string): Record<string, unknown> | undefined {
  try {
    const value = JSON.parse(text || '{}')
    return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : undefined
  } catch { return undefined }
}

function hiddenKeys(ctx: unknown): string[] {
  if (!ctx || typeof ctx !== 'object') return []
  return Object.keys(ctx as Record<string, unknown>).filter(isSensitiveKey)
}

function maskContext(ctx: unknown): Record<string, string> {
  if (!ctx || typeof ctx !== 'object') return {}
  const out: Record<string, string> = {}
  for (const [k, v] of Object.entries(ctx as Record<string, unknown>)) out[k] = maskValue(k, v)
  return out
}
