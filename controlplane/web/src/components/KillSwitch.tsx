import { useState, type FormEvent } from 'react'
import { get, send } from '../api'
import { Modal } from './ui'

/**
 * Bentuk `GET/POST /api/control/switches` (controlplane/api/schemas.py `SwitchState`).
 * `kill_switch_active` integer 0/1, bukan boolean.
 */
export type SwitchState = {
  scheduler_status: 'active' | 'paused'
  kill_switch_active: number
  drain_mode: number
}

type Props = {
  /** `null` = status belum diketahui (endpoint gagal / belum selesai dimuat). */
  active: boolean | null
  onChanged: (next: SwitchState) => void
}

/**
 * Global kill switch (docs/control_plane_web_app_specification.md §5.1).
 *
 * Proteksi konfirmasi bukan "OK/Cancel": operator harus mengetik kata yang tepat
 * — `KILL` untuk mengaktifkan, `UNLOCK` untuk menonaktifkan. Backend menolak
 * request tanpa `confirm:true` (control.py: 400 `confirm_required`), jadi body
 * selalu memuatnya. Dialog hanya ditutup setelah server menjawab 200; bila
 * gagal, galat tampil di dialog dan dialog tetap terbuka.
 */
export function KillSwitch({ active, onChanged }: Props) {
  const [open, setOpen] = useState(false)
  const [word, setWord] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const on = active === true
  const required = on ? 'UNLOCK' : 'KILL'
  const valid = word === required
  const unknown = active === null

  function openDialog() {
    setWord('')
    setError('')
    setOpen(true)
  }

  function closeDialog() {
    if (busy) return
    setOpen(false)
    setWord('')
    setError('')
  }

  async function submit(event?: FormEvent) {
    event?.preventDefault()
    if (!valid || busy) return
    setBusy(true)
    setError('')
    try {
      const response = await send<Partial<SwitchState> | undefined>('/api/control/switch', 'POST', {
        key: 'kill_switch_active',
        value: on ? 0 : 1,
        confirm: true,
      })
      // Respons POST adalah state terbaru; bila bentuknya tidak lengkap
      // (mis. mock dev), baca ulang endpoint switches — jangan menebak nilai.
      const next = typeof response?.kill_switch_active === 'number'
        ? (response as SwitchState)
        : await get<SwitchState>('/api/control/switches')
      onChanged(next)
      setOpen(false)
      setWord('')
    } catch (e: any) {
      setError(e?.message || 'Gagal mengubah kill switch')
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <button
        type="button"
        className={`button danger kill-switch${on ? ' active' : ''}`}
        data-testid="kill-switch"
        aria-pressed={active === null ? undefined : on}
        aria-haspopup="dialog"
        title={unknown ? 'Status kill switch belum diketahui' : on ? 'Kill switch aktif — klik untuk menonaktifkan' : 'Aktifkan kill switch global'}
        onClick={openDialog}
      >
        {on ? 'KILL AKTIF' : 'KILL SWITCH'}
      </button>
      {open && (
        <Modal title={on ? 'Nonaktifkan kill switch' : 'Aktifkan kill switch'} onClose={closeDialog}>
          <form onSubmit={submit}>
            <p className="small dim">
              {on
                ? 'Kill switch sedang AKTIF: pekerjaan baru ditolak dan run yang berjalan sudah dihentikan. Menonaktifkan mengizinkan orchestrator menjadwalkan pekerjaan lagi.'
                : 'Mengaktifkan kill switch menghentikan semua run berjalan (process group) dan menolak pekerjaan baru sampai dinonaktifkan. Tindakan ini tercatat sebagai event kritis.'}
            </p>
            {unknown && <p className="small dim">Status saat ini belum diketahui — aksi di bawah mengasumsikan kill switch nonaktif.</p>}
            <label className="form-label" htmlFor="kill-confirm-input">Ketik {required} untuk melanjutkan</label>
            <input
              id="kill-confirm-input"
              className="input mono"
              data-testid="kill-confirm-input"
              value={word}
              onChange={(e) => setWord(e.target.value)}
              autoComplete="off"
              autoFocus
              aria-describedby="kill-confirm-hint"
            />
            <p id="kill-confirm-hint" className="small dim">
              Tombol konfirmasi aktif hanya bila teks tepat <span className="mono">{required}</span> (huruf besar).
            </p>
            {error && <p className="error small" role="alert" data-testid="kill-error">{error}</p>}
            <div className="drawer-actions">
              <button
                type="submit"
                className="button danger kill-confirm"
                data-testid="kill-confirm-submit"
                disabled={!valid || busy}
              >
                {busy ? 'Memproses…' : on ? 'NONAKTIFKAN' : 'AKTIFKAN'}
              </button>
              <button type="button" className="button" onClick={closeDialog} disabled={busy}>Batal</button>
            </div>
          </form>
        </Modal>
      )}
    </>
  )
}
