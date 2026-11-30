const nav = [
  { page: 'overview', label: 'Overview', href: '#/overview' },
  { page: 'runs', label: 'Runs', href: '#/runs' },
  { page: 'kanban', label: 'Targets', href: '#/targets' },
  { page: 'findings', label: 'Findings', href: '#/findings' },
  { page: 'settings', label: 'Settings', href: '#/settings' },
] as const

/**
 * Bentuk data `GET /healthz` yang dipakai sidebar (controlplane/api/routers/system.py):
 * `workers` hanya berisi worker_runs berstatus `running`.
 */
export type WorkerInfo = { run_id?: string | null; target_id?: string | null; pid?: number | null; pgid?: number | null }
export type HealthPayload = { state?: string; orchestrator?: { state?: string | null; pid?: number | null; workers?: WorkerInfo[] | null } | null }
export type HealthState = 'loading' | 'ok' | 'error'

const DASH = '—'

/**
 * Sidebar tidak fetch sendiri: `App` yang memegang data /healthz. Bila endpoint
 * gagal, semua nilai status jatuh ke `—` — tidak ada host/pid karangan, dan dot
 * hanya hijau saat benar-benar ada worker running.
 */
export function Sidebar({ collapsed, page, health, healthState, onLogout }: { collapsed: boolean; page: string; health: HealthPayload | null; healthState: HealthState; onLogout: () => void }) {
  const ok = healthState === 'ok'
  const workers = ok ? health?.orchestrator?.workers ?? [] : []
  const active = workers[0]
  const hasWorker = workers.length > 0
  const targetLabel = ok ? active?.target_id ?? 'Tidak ada worker aktif' : DASH
  const footerLabel = !ok
    ? DASH
    : active?.pid != null
      ? `worker pid ${active.pid}`
      : health?.orchestrator?.state
        ? `orchestrator ${health.orchestrator.state}`
        : DASH
  return (
    <aside className="sidebar">
      <div className="brand"><div className="brand-mark">BH</div><div className="brand-copy"><strong>BH Monitor</strong><small>MONITOR OPS</small></div></div>
      <div className="scope-card" data-health={healthState} data-workers={workers.length} title={`${targetLabel} · ${footerLabel}`}>
        <div><strong data-testid="sidebar-target">{targetLabel}</strong><small>{hasWorker ? 'WORKER RUNNING' : 'IDLE'}</small></div>
        <span className={`scope-dot${hasWorker ? '' : ' idle'}`} aria-hidden="true" />
      </div>
      <div className="nav-label">MONITOR</div>
      <nav className="nav">
        {nav.map((item) => <NavItem key={item.page} item={item} active={page === item.page} collapsed={collapsed} />)}
      </nav>
      <div className="nav-divider" />
      <div className="nav-label">SYSTEM</div>
      <button className="nav-item nav-logout" onClick={onLogout} title="Keluar" aria-label="Keluar"><span className="nav-icon" aria-hidden="true">⎋</span>{!collapsed && <span>Keluar</span>}</button>
      <div className="sidebar-footer"><span className={`footer-dot${hasWorker ? '' : ' idle'}`} aria-hidden="true" /><span className="footer-text" data-testid="sidebar-footer">{footerLabel}</span></div>
    </aside>
  )
}
function NavItem({ item, active, collapsed }: { item: { page: string; label: string; href: string }; active: boolean; collapsed: boolean }) {
  return <a className={`nav-item${active ? ' active' : ''}`} href={item.href} aria-label={item.label} aria-current={active ? 'page' : undefined} title={item.label}><span className="nav-icon" aria-hidden="true">▪</span>{!collapsed && <span>{item.label}</span>}</a>
}
