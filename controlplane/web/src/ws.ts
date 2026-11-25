import { mockEnabled, mockEvent } from './mock'

/**
 * Kontrak server (controlplane/api/ws.py):
 *   - tanpa auth valid dalam 5 dtk -> tutup 4401
 *   - hello {last_event_id} setelah auth
 *   - event {data} bertahap (tail 500 ms)
 *   - state {entity:"run", data} bila ringkasan run aktif berubah
 *   - resume: query `since_id` ATAU pesan {"type":"resume","since_id":N}
 *   - ping tiap 20 dtk
 *
 * PENTING: tanpa `since_id` eksplisit server TIDAK mengirim backlog (klien
 * me-resume lewat REST). Karena itu `connect()` selalu mengirim since_id
 * eksplisit dari yang pertama; reconnect melanjutkan dari id terakhir.
 */
export type WsState = 'connecting' | 'connected' | 'disconnected'
/**
 * Frame dari server. `data` ada pada `type:"event"`; `state{entity:"run"`
 * membawa ringkasan run aktif (run_id di level atas, sisanya di `data.state`).
 * `received` = id terakhir yang sudah terlihat klien; dipakai pemanggil untuk
 * menyelaraskan resume tanpa membaca ulang backlog.
 */
export type WsEvent = { type?: string; entity?: string; run_id?: string; data?: any; state?: any; received?: number; [key: string]: unknown }
export type WsCallbacks = {
  onState?: (state: WsState) => void
  onEvent?: (event: WsEvent) => void
  /** hello + backlog selesai: titik aman membaca preview, bukan "tersambung". */
  onOpen?: (sinceId: number) => void
  /** true bila penutupan disengaja klien (logout/close). */
  onBeforeReconnect?: () => void
}

export class ControlSocket {
  private socket: WebSocket | null = null
  private stopped = true
  private retry = 0
  private timer: number | null = null
  private sinceId = 0
  private mockTimer: number | null = null
  private mockId = 100
  /** `close()` menghentikan reconnect; `disconnect()` memutus untuk diresume. */
  private reconnect = true
  constructor(private callbacks: WsCallbacks = {}) {}

  get lastEventId() { return this.sinceId }

  /** Sambung pertama kali (atau setelah logout). Badge baru hijau setelah hello. */
  connect() {
    if (this.socket && !this.stopped) return
    this.stopped = false
    this.reconnect = true
    this.callbacks.onState?.('connecting')
    if (mockEnabled) { this.mockLoop(); return }
    this.open()
  }

  /** Putus sengaja (mis. pengujian resume) — reconnect otomatis tetap berjalan. */
  disconnect() {
    if (mockEnabled) return
    this.socket?.close()
    this.socket = null
  }

  /** Set posisi lanjut. Dipakai klien untuk menyelaraskan dengan REST backlog. */
  resumeFrom(id: number) {
    if (Number.isFinite(id) && id >= 0) this.sinceId = id
    if (this.socket && this.socket.readyState === WebSocket.OPEN) {
      this.socket.send(JSON.stringify({ type: 'resume', since_id: this.sinceId }))
    }
  }

  close() {
    this.stopped = true
    this.reconnect = false
    if (this.mockTimer) window.clearInterval(this.mockTimer)
    if (this.timer) window.clearTimeout(this.timer)
    this.socket?.close()
    this.socket = null
    this.callbacks.onState?.('disconnected')
  }

  private mockLoop() {
    this.callbacks.onState?.('connected')
    this.callbacks.onOpen?.(this.mockId)
    this.mockTimer = window.setInterval(() => {
      if (this.stopped) return
      this.mockId += 1
      this.callbacks.onEvent?.({ type: 'event', data: mockEvent(this.mockId) })
    }, 2500)
  }

  private schedule() {
    if (this.stopped || !this.reconnect) return
    const delay = Math.min(1000 * (2 ** this.retry), 15000)
    this.retry += 1
    this.callbacks.onBeforeReconnect?.()
    this.timer = window.setTimeout(() => this.open(), delay)
  }

  private open() {
    if (this.stopped) return
    this.callbacks.onState?.('connecting')
    const token = localStorage.getItem('cp_token')
    const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
    const params = new URLSearchParams()
    if (token) params.set('token', token)
    // sejak koneksi pertama: selalu eksplisit, kalau tidak server tidak backfill.
    params.set('since_id', String(this.sinceId))
    const ws = new WebSocket(`${protocol}//${location.host}/ws?${params.toString()}`)
    this.socket = ws
    let greeted = false
    // onopen TIDAK menandai 'connected': handshake auth baru lolos saat hello.
    ws.onmessage = (message) => {
      let frame: any
      try { frame = JSON.parse(message.data) } catch { return }
      if (!frame || typeof frame !== 'object') return
      if (frame.type === 'hello') {
        greeted = true
        this.retry = 0
        const last = typeof frame.last_event_id === 'number' ? frame.last_event_id : this.sinceId
        this.sinceId = Math.max(this.sinceId, last ?? 0)
        this.callbacks.onState?.('connected')
        this.callbacks.onOpen?.(this.sinceId)
        return
      }
      if (frame.type === 'ping') {
        if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: 'pong' }))
        return
      }
      if (frame.type === 'event' && frame.data) {
        const id = frame.data.id
        if (typeof id === 'number') this.sinceId = Math.max(this.sinceId, id)
        this.callbacks.onEvent?.({ type: 'event', data: frame.data, received: this.sinceId })
        return
      }
      if (frame.type === 'state') {
        if (!greeted) { greeted = true; this.callbacks.onState?.('connected'); this.callbacks.onOpen?.(this.sinceId) }
        const entity = frame.entity
        const runId = frame.data?.run_id
        this.callbacks.onEvent?.({ type: 'state', entity, run_id: runId, state: frame.data, received: this.sinceId })
      }
    }
    ws.onclose = (event) => {
      this.socket = null
      this.callbacks.onState?.('disconnected')
      if (event.code === 4401) {
        // Token ditolak: reconnect hanya membakar CPU. Biarkan sesi memutus sendiri.
        localStorage.removeItem('cp_token')
        this.stopped = true
        return
      }
      this.schedule()
    }
    ws.onerror = () => ws.close()
  }
}
