import { useCallback, useEffect, useMemo, useState } from 'react'
import { get, send } from '../api'
import { Badge, Drawer, EmptyState, ErrorState, Loading } from '../components/ui'
import { renderMarkdown } from '../markdown'

const PAGE = 25
const severities = ['semua', 'critical', 'high', 'medium', 'low'] as const
// N19: kategori = golongan temuan (valid/invalid/staging); status = siklus hidup
// (draft/verifying/submitted/accepted/duplicate/out_of_scope) — dipisah agar
// operator bisa menandai laporan tanpa mengubah kategori validitas.
const categories = ['semua', 'valid', 'invalid', 'staging'] as const
const statusFilters = ['semua', 'draft', 'verifying', 'submitted', 'accepted', 'duplicate', 'out_of_scope'] as const
const statusOptions = ['draft', 'verifying', 'submitted', 'accepted', 'duplicate', 'out_of_scope'] as const

type SortKey = 'created_at' | 'title' | 'target_id' | 'severity' | 'status'
type SortDir = 'asc' | 'desc'
const severityRank: Record<string, number> = { critical: 4, high: 3, medium: 2, low: 1 }
const statusRank: Record<string, number> = {
  draft: 0, verifying: 1, submitted: 2, accepted: 3, duplicate: 4, out_of_scope: 5,
}

function cap(s: string | null | undefined): string {
  if (!s) return '—'
  return s.replace(/_/g, ' ').replace(/^\w/, (c) => c.toUpperCase())
}

export function Findings() {
  const [items, setItems] = useState<any[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(0)
  const [severity, setSeverity] = useState<string>('semua')
  const [category, setCategory] = useState<string>('semua')
  const [status, setStatus] = useState<string>('semua')
  const [q, setQ] = useState('')
  const [sortKey, setSortKey] = useState<SortKey>('created_at')
  const [sortDir, setSortDir] = useState<SortDir>('desc')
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
    if (category !== 'semua') params.set('category', category)
    // findings.py tidak punya parameter `q`; pencarian difilter di klien atas
    // baris halaman ini supaya tidak menampilkan hasil kosong palsu.
    get(`/api/findings?${params}`).then((r) => { setItems(r.items); setTotal(r.total) }).catch((e) => setError(e.message)).finally(() => setLoading(false))
  }, [page, severity, status, category])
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

  async function changeStatus(id: string, next: string, category?: string) {
    try {
      await send(`/api/findings/${id}/status`, 'PATCH', { status: next, ...(category ? { category } : {}) })
      const d = await get(`/api/findings/${id}`)
      setDetail(d); load()
    } catch (e: any) { alert(e.message) }
  }

  function toggleSort(key: SortKey) {
    if (sortKey === key) { setSortDir((d) => (d === 'asc' ? 'desc' : 'asc')); return }
    setSortKey(key); setSortDir(key === 'created_at' || key === 'severity' ? 'desc' : 'asc')
  }

  const shown = useMemo(() => {
    const catVal = (f: any): string => f.category ?? 'staging'
    let rows = items
    if (category !== 'semua') rows = rows.filter((f) => catVal(f) === category)
    const needle = q.trim().toLowerCase()
    if (needle) rows = rows.filter((f) => `${f.title} ${f.target_id} ${f.bug_class}`.toLowerCase().includes(needle))
    const dir = sortDir === 'asc' ? 1 : -1
    return [...rows].sort((a, b) => {
      const k = sortKey
      if (k === 'severity') return ((severityRank[a.severity] || 0) - (severityRank[b.severity] || 0)) * dir
      if (k === 'status') return ((statusRank[a.status] ?? 99) - (statusRank[b.status] ?? 99)) * dir
      return String(a[k] ?? '').localeCompare(String(b[k] ?? '')) * dir
    })
  }, [items, category, q, sortKey, sortDir])

  const pages = Math.max(1, Math.ceil(total / PAGE))
  const arrow = (key: SortKey) => (sortKey === key ? (sortDir === 'asc' ? ' ↑' : ' ↓') : '')
  return (
    <div>
      <div className="page-head">
        <div><div className="eyebrow mono">TRIAGE DECK</div><h1>Findings</h1><p>Tabel temuan + preview laporan ter-render & bukti mentah.</p></div>
        <button className="icon-button refresh-btn" title="Muat ulang" aria-label="Muat ulang" onClick={load}>
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-2.64-6.36" /><polyline points="21 3 21 9 15 9" /></svg>
        </button>
      </div>
      <div className="toolbar">
        <input className="input" placeholder="Cari judul/target…" value={q} onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && setPage(0)} />
        <div className="segmented">{severities.map((s) => <button key={s} className={severity === s ? 'active' : ''} onClick={() => { setSeverity(s); setPage(0) }}>{cap(s)}</button>)}</div>
        <div className="segmented">{categories.map((s) => <button key={s} className={category === s ? 'active' : ''} onClick={() => { setCategory(s); setPage(0) }}>{cap(s)}</button>)}</div>
        <div className="segmented">{statusFilters.map((s) => <button key={s} className={status === s ? 'active' : ''} onClick={() => { setStatus(s); setPage(0) }}>{cap(s)}</button>)}</div>
      </div>
      {loading && <Loading />}
      {!loading && error && <ErrorState message={error} onRetry={load} />}
      {!loading && !error && shown.length === 0 && <EmptyState>{items.length ? 'Tidak ada finding yang cocok dengan pencarian.' : 'Belum ada finding.'}</EmptyState>}
      {!loading && !error && shown.length > 0 && (
        <>
          <div className="table-scroll">
            <table className="table findings-table">
              <thead>
                <tr>
                  <th className="sortable" onClick={() => toggleSort('title')} role="button" aria-sort={sortKey === 'title' ? (sortDir === 'asc' ? 'ascending' : 'descending') : 'none'}>Judul{arrow('title')}</th>
                  <th className="sortable" onClick={() => toggleSort('target_id')} role="button" aria-sort={sortKey === 'target_id' ? (sortDir === 'asc' ? 'ascending' : 'descending') : 'none'}>Target{arrow('target_id')}</th>
                  <th className="sortable" onClick={() => toggleSort('severity')} role="button" aria-sort={sortKey === 'severity' ? (sortDir === 'asc' ? 'ascending' : 'descending') : 'none'}>Severity{arrow('severity')}</th>
                  <th>Kategori</th>
                  <th className="sortable" onClick={() => toggleSort('status')} role="button" aria-sort={sortKey === 'status' ? (sortDir === 'asc' ? 'ascending' : 'descending') : 'none'}>Status{arrow('status')}</th>
                  <th className="sortable" onClick={() => toggleSort('created_at')} role="button" aria-sort={sortKey === 'created_at' ? (sortDir === 'asc' ? 'ascending' : 'descending') : 'none'}>Tanggal{arrow('created_at')}</th>
                </tr>
              </thead>
              <tbody>{shown.map((f) => {
                const cat = f.category ?? 'staging'
                return (
                  <tr key={f.id} className="clickable" data-finding-id={f.id} onClick={() => setOpenId(f.id)}>
                    <td>{f.title}</td>
                    <td className="mono">{f.target_id}</td>
                    <td><Badge tone={sevClass(f.severity)}>{cap(f.severity)}</Badge></td>
                    <td><Badge tone={cat === 'valid' ? 'green' : cat === 'invalid' ? 'red' : 'blue'}>{cap(cat)}</Badge></td>
                    <td><Badge tone={f.status === 'valid' || f.status === 'accepted' || f.status === 'submitted' ? 'green' : f.status === 'invalid' || f.status === 'out_of_scope' ? 'red' : ''}>{cap(f.status)}</Badge></td>
                    <td className="mono dim">{f.created_at}</td>
                  </tr>
                )
              })}</tbody>
            </table>
          </div>
          <div className="pager"><button className="button" disabled={page === 0} onClick={() => setPage((p) => p - 1)}>←</button><span className="mono dim">Halaman {page + 1}/{pages} · {total} rows</span><button className="button" disabled={page + 1 >= pages} onClick={() => setPage((p) => p + 1)}>→</button></div>
        </>
      )}
      {openId && detailLoading && <Drawer title="Finding" onClose={() => { setOpenId(null); setDetail(null) }}><Loading /></Drawer>}
      {openId && !detailLoading && detailError && <Drawer title="Finding" onClose={() => { setOpenId(null); setDetail(null) }}><ErrorState message={detailError} onRetry={() => loadDetail(openId)} /></Drawer>}
      {openId && !detailLoading && detail && (
        <Drawer title={`Finding · ${detail.id}`} onClose={() => { setOpenId(null); setDetail(null); setDetailError('') }}>
          <h3 className="finding-title">{detail.title}</h3>
          <div className="kv-list">
            <div><span className="dim">Target</span><span className="mono">{detail.target_id}</span></div>
            <div><span className="dim">Severity</span><Badge tone={sevClass(detail.severity)}>{cap(detail.severity)}</Badge></div>
            <div><span className="dim">Kategori</span><Badge tone={detail.category === 'valid' ? 'green' : detail.category === 'invalid' ? 'red' : 'blue'}>{cap(detail.category ?? 'staging')}</Badge></div>
            <div><span className="dim">Status</span><Badge tone={detail.status === 'valid' || detail.status === 'accepted' || detail.status === 'submitted' ? 'green' : detail.status === 'invalid' || detail.status === 'out_of_scope' ? 'red' : ''}>{cap(detail.status)}</Badge></div>
            <div><span className="dim">Bug class</span><span>{cap(detail.bug_class)}</span></div>
            <div><span className="dim">Dibuat</span><span className="mono dim">{detail.created_at}</span></div>
            {detail.verified_at && <div><span className="dim">Terverifikasi</span><span className="mono dim">{detail.verified_at}</span></div>}
          </div>
          <div className="report-grid">
            <section><h4>Laporan</h4><div className="markdown" dangerouslySetInnerHTML={{ __html: renderMarkdown(detail.poc_markdown || '') }} /></section>
            <section><h4>Raw request/response</h4><pre className="mono raw-box">{detail.raw_request_response || '—'}</pre>{detail.verification_proof && <><h4>Bukti verifikasi</h4><pre className="mono raw-box">{detail.verification_proof}</pre></>}</section>
          </div>
          <div className="toolbar"><span>Kategori:</span>{categories.filter((c) => c !== 'semua').map((c) => <button key={c} className={`button small-btn${(detail.category ?? 'staging') === c ? ' active' : ''}`} onClick={() => changeStatus(detail.id, detail.status, c)}>{cap(c)}</button>)}</div>
          <div className="toolbar"><span>Status:</span>{statusOptions.map((s) => <button key={s} className={`button small-btn${detail.status === s ? ' active' : ''}`} onClick={() => changeStatus(detail.id, s)}>{cap(s)}</button>)}</div>
        </Drawer>
      )}
    </div>
  )
}
function sevClass(s: string) { return s === 'critical' ? 'red' : s === 'high' ? 'amber' : s === 'medium' ? 'blue' : '' }
