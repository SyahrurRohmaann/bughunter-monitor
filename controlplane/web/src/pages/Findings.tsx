import { useCallback, useEffect, useState } from 'react'
import { get, send } from '../api'
import { Badge, Drawer, EmptyState, ErrorState, Loading } from '../components/ui'
import { renderMarkdown } from '../markdown'

const PAGE = 10
const severities = ['semua', 'critical', 'high', 'medium', 'low'] as const
const statusFilters = ['semua', 'valid', 'invalid', 'draft', 'verifying', 'submitted'] as const

export function Findings() {
  const [items, setItems] = useState<any[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(0)
  const [severity, setSeverity] = useState<string>('semua')
  const [status, setStatus] = useState<string>('semua')
  const [q, setQ] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [openId, setOpenId] = useState<string | null>(null)
  const [detail, setDetail] = useState<any | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState('')

  const load = useCallback(() => {
    setLoading(true); setError('')
    const params = new URLSearchParams({ limit: String(PAGE), offset: String(page * PAGE) })
    if (severity !== 'semua') params.set('severity', severity)
    if (status !== 'semua') params.set('status', status)
    // findings.py tidak punya parameter `q`; pencarian difilter di klien atas
    // baris halaman ini supaya tidak menampilkan hasil kosong palsu.
    get(`/api/findings?${params}`).then((r) => { setItems(r.items); setTotal(r.total) }).catch((e) => setError(e.message)).finally(() => setLoading(false))
  }, [page, severity, status])
  useEffect(() => { load() }, [load])

  const loadDetail = useCallback((id: string) => {
    // Detail finding sebelumnya tidak boleh tampil saat id berganti.
    setDetailLoading(true); setDetailError(''); setDetail(null)
    get(`/api/findings/${id}`)
      .then((d) => setDetail(d))
      .catch((e: any) => { setDetail(null); setDetailError(e?.message || 'Gagal memuat detail') })
      .finally(() => setDetailLoading(false))
  }, [])
  useEffect(() => { if (openId) loadDetail(openId) }, [openId, loadDetail])

  async function changeStatus(id: string, next: string) {
    try {
      await send(`/api/findings/${id}/status`, 'PATCH', { status: next })
      const d = await get(`/api/findings/${id}`)
      setDetail(d); load()
    } catch (e: any) { alert(e.message) }
  }

  const needle = q.trim().toLowerCase()
  const shown = needle ? items.filter((f) => `${f.title} ${f.target_id} ${f.bug_class}`.toLowerCase().includes(needle)) : items
  const pages = Math.max(1, Math.ceil(total / PAGE))
  return (
    <div>
      <div className="page-head">
        <div><div className="eyebrow mono">TRIAGE DECK</div><h1>Findings</h1><p>Tabel temuan + preview laporan ter-render & bukti mentah.</p></div>
        <button className="button" onClick={load}>Muat ulang</button>
      </div>
      <div className="toolbar">
        <input className="input" placeholder="Cari judul/target…" value={q} onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && setPage(0)} />
        <div className="segmented">{severities.map((s) => <button key={s} className={severity === s ? 'active' : ''} onClick={() => { setSeverity(s); setPage(0) }}>{s}</button>)}</div>
        <div className="segmented">{statusFilters.map((s) => <button key={s} className={status === s ? 'active' : ''} onClick={() => { setStatus(s); setPage(0) }}>{s}</button>)}</div>
      </div>
      {loading && <Loading />}
      {!loading && error && <ErrorState message={error} onRetry={load} />}
      {!loading && !error && shown.length === 0 && <EmptyState>{items.length ? "Tidak ada finding yang cocok dengan pencarian." : "Belum ada finding."}<button className="button primary" onClick={load}>Muat ulang</button></EmptyState>}
      {!loading && !error && shown.length > 0 && (
        <>
          <table className="table">
            <thead><tr><th>Judul</th><th>Target</th><th>Severity</th><th>Status</th><th>Tanggal</th></tr></thead>
            <tbody>{shown.map((f) => (
              <tr key={f.id} className="clickable" data-finding-id={f.id} onClick={() => setOpenId(f.id)}>
                <td>{f.title}</td><td className="mono">{f.target_id}</td>
                <td><Badge tone={sevClass(f.severity)}>{f.severity}</Badge></td>
                <td><Badge tone={f.status === 'valid' ? 'green' : f.status === 'invalid' ? 'red' : f.status === 'submitted' ? 'green' : ''}>{f.status}</Badge></td>
                <td className="mono dim">{f.created_at}</td>
              </tr>
            ))}</tbody>
          </table>
          <div className="pager"><button className="button" disabled={page === 0} onClick={() => setPage((p) => p - 1)}>←</button><span className="mono dim">Halaman {page + 1}/{pages} · {total} rows</span><button className="button" disabled={page + 1 >= pages} onClick={() => setPage((p) => p + 1)}>→</button></div>
        </>
      )}
      {openId && detailLoading && <Drawer title="Finding" onClose={() => { setOpenId(null); setDetail(null) }}><Loading /></Drawer>}
      {openId && !detailLoading && detailError && <Drawer title="Finding" onClose={() => { setOpenId(null); setDetail(null) }}><ErrorState message={detailError} onRetry={() => loadDetail(openId)} /></Drawer>}
      {openId && !detailLoading && detail && (
        <Drawer title={`Finding · ${detail.id}`} onClose={() => { setOpenId(null); setDetail(null); setDetailError('') }}>
          <div className="report-grid">
            <section><h4>Laporan</h4><div className="markdown" dangerouslySetInnerHTML={{ __html: renderMarkdown(detail.poc_markdown || '') }} /></section>
            <section><h4>Raw request/response</h4><pre className="mono raw-box">{detail.raw_request_response || '—'}</pre></section>
          </div>
          <div className="toolbar"><span>Status:</span>{['draft', 'verifying', 'valid', 'invalid', 'submitted'].map((s) => <button key={s} className="button small-btn" onClick={() => changeStatus(detail.id, s)}>{s}</button>)}</div>
        </Drawer>
      )}
    </div>
  )
}
function sevClass(s: string) { return s === 'critical' ? 'red' : s === 'high' ? 'amber' : s === 'medium' ? 'blue' : '' }
