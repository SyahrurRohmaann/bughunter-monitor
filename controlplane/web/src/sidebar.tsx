import type { ReactNode } from 'react'

const nav = [
  { page: 'overview', label: 'Overview', icon: '◈', href: '#/overview' },
  { page: 'runs', label: 'Runs', icon: '◷', href: '#/runs' },
  { page: 'kanban', label: 'Targets', icon: '⛁', href: '#/targets' },
  { page: 'findings', label: 'Findings', icon: '◫', href: '#/findings' },
  { page: 'settings', label: 'Settings', icon: '◔', href: '#/settings' },
] as const

export function Sidebar({ collapsed, page }: { collapsed: boolean; page: string }) {
  return (
    <aside className="sidebar">
      <div className="brand"><div className="brand-mark">BH</div><div className="brand-copy"><strong>BH Monitor</strong><small>MONITOR OPS</small></div></div>
      <div className="scope-card"><div><strong>Target aktif</strong><small>demo.example.test</small></div><span className="scope-dot" /></div>
      <div className="nav-label">MONITOR</div>
      <nav className="nav">
        {nav.map((item) => <NavItem key={item.page} item={item} active={page === item.page} collapsed={collapsed} />)}
      </nav>
      <div className="nav-divider" />
      <div className="nav-label">SYSTEM</div>
      <div className="sidebar-footer"><span className="footer-dot" /><span className="footer-text">worker pid 1420</span></div>
    </aside>
  )
}
function NavItem({ item, active, collapsed }: { item: { page: string; label: string; icon: ReactNode; href: string }; active: boolean; collapsed: boolean }) {
  return <a className={`nav-item${active ? ' active' : ''}`} href={item.href}><span className="nav-icon">{item.icon}</span>{!collapsed && <span>{item.label}</span>}</a>
}
