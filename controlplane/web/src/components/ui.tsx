import { useEffect, type ReactNode } from 'react'

export function Badge({ tone = '', children }: { tone?: string; children: ReactNode }) {
  return <span className={`badge ${tone}`}>{children}</span>
}

export function StatusDot({ ok }: { ok: boolean }) {
  return <span className={`status-dot ${ok ? 'ok' : 'down'}`} aria-label={ok ? 'tersambung' : 'terputus'} />
}

export function EmptyState({ children, action }: { children: ReactNode; action?: ReactNode }) {
  return <div className="panel empty">{children}{action && <div className="empty-action">{action}</div>}</div>
}

export function Loading() { return <div className="panel loading">Memuat…</div> }

export function ErrorState({ message, onRetry }: { message: string; onRetry: () => void }) {
  return <div className="panel error">Gagal: {message}<div className="empty-action"><button className="button" onClick={onRetry}>Coba lagi</button></div></div>
}

export function Drawer({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])
  return (
    <div className="drawer-right" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className="drawer-panel" role="dialog" aria-label={title}>
        <div className="drawer-head"><strong>{title}</strong><button className="icon-button" aria-label="Tutup" onClick={onClose}>×</button></div>
        <div className="drawer-body">{children}</div>
      </div>
    </div>
  )
}

export function Modal({ title, onClose, children, tone }: {
  title: string
  onClose: () => void
  children: ReactNode
  tone?: 'error'
}) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])
  return (
    <div className="modal-backdrop" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className={`modal panel${tone ? ' alert' : ''}`} role={tone ? 'alertdialog' : 'dialog'} aria-label={title}>
        <div className="drawer-head">
          {tone === 'error' && <span className="alert-mark" aria-hidden="true">!</span>}
          <strong>{title}</strong>
          <button className="icon-button" aria-label="Tutup" onClick={onClose}>×</button>
        </div>
        <div className="modal-body">{children}</div>
      </div>
    </div>
  )
}
