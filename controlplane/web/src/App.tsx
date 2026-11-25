import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { get, onUnauthorized } from './api'
import { ControlSocket, type WsState } from './ws'
import { Sidebar, type HealthPayload, type HealthState } from './sidebar'
import { KillSwitch, type SwitchState } from './components/KillSwitch'
import { Overview } from './pages/Overview'
import { Runs } from './pages/Runs'
import { AgentTrace } from './pages/AgentTrace'
import { Kanban } from './pages/Kanban'
import { Findings } from './pages/Findings'
import { Gate } from './pages/GateModal'
import { LogStream } from './pages/LogStream'
import { Settings } from './pages/Settings'
import { Login } from './pages/Login'

type Route = { page: 'overview' | 'runs' | 'trace' | 'kanban' | 'findings' | 'gate' | 'logs' | 'settings'; runId?: string }
const titles: Record<Route['page'], string> = { overview: 'Overview', runs: 'Runs', trace: 'Run · Agent Steps', kanban: 'Targets', findings: 'Findings', gate: 'Gate', logs: 'Log Stream', settings: 'Settings' }

function parseRoute(): Route {
  const hash = location.hash.replace(/^#\/?/, '')
  const [first, second] = hash.split('/')
  if (first === 'runs' && second) return { page: 'trace', runId: decodeURIComponent(second) }
  if (first === 'runs') return { page: 'runs' }
  if (first === 'targets') return { page: 'kanban' }
  if (first === 'findings') return { page: 'findings' }
  if (first === 'gate') return { page: 'gate' }
  if (first === 'logs') return { page: 'logs' }
  if (first === 'settings') return { page: 'settings' }
  return { page: 'overview' }
}

export function App() {
  const [route, setRoute] = useState<Route>(parseRoute)
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem('cp_side_collapsed') === '1')
  const [drawer, setDrawer] = useState(false)
  const [token, setToken] = useState(() => localStorage.getItem('cp_token'))
  const [wsState, setWsState] = useState<WsState>('connecting')
  const [health, setHealth] = useState<HealthPayload | null>(null)
  const [healthState, setHealthState] = useState<HealthState>('loading')
  const [switches, setSwitches] = useState<SwitchState | null>(null)
  // Dinaikkan HANYA saat operator benar-benar mengubah switch (bukan oleh
  // polling 10 dtk). Halaman yang menampilkan keadaan run memakainya sebagai
  // pemicu muat ulang: kill switch membunuh run di server, jadi data di layar
  // harus dibaca ulang — tanpa polling tambahan.
  const [dataVersion, setDataVersion] = useState(0)
  const [socket] = useState(() => new ControlSocket({ onState: setWsState }))

  // /healthz publik (tanpa token) — sidebar memakai data NYATA: target dari
  // orchestrator.workers[0], pid worker, dan dot hijau hanya bila ada worker.
  //
  // `dataVersion` ikut jadi dependensi: kill switch membunuh run di server, jadi
  // satu perubahan switch = satu fetch health baru. Tanpa ini sidebar tetap
  // menampilkan dot hijau + pid run yang sudah `killed` (N12).
  //
  // Penghitung generasi: bila pengguna menekan switch dua kali cepat, respons
  // health lama yang selesai belakangan tidak boleh menimpa hasil yang baru.
  const healthGeneration = useRef(0)
  useEffect(() => {
    if (!token) return
    let alive = true
    const mine = ++healthGeneration.current
    const loadHealth = () => {
      get<HealthPayload>('/healthz')
        .then((data) => {
          if (!alive || mine !== healthGeneration.current) return
          setHealth(data ?? null)
          setHealthState('ok')
        })
        .catch(() => {
          if (!alive || mine !== healthGeneration.current) return
          setHealth(null)
          setHealthState('error')
        })
    }
    // Saat refresh (kill switch berubah) `health` sengaja TIDAK dikosongkan
    // lebih dulu: sidebar akan berkedip ke `—`. Nilai lama dipertahankan sampai
    // hasil baru tiba. Bila sebelumnya error, `health` sudah `null` — tidak ada
    // nilai lama yang bisa dipertahankan, dan itu memang benar.
    loadHealth()
    const timer = window.setInterval(loadHealth, 10000)
    return () => { alive = false; window.clearInterval(timer) }
  }, [token, dataVersion])

  // Status kill switch & scheduler — sumber topbar. Polling 10 dtk seperti
  // /healthz; kegagalan membuat state `null` (topbar menampilkan `—`), bukan
  // nilai lama yang bisa menyesatkan operator.
  useEffect(() => {
    if (!token) return
    let alive = true
    const loadSwitches = () => {
      get<SwitchState>('/api/control/switches')
        .then((data) => { if (alive) setSwitches(data ?? null) })
        .catch(() => { if (alive) setSwitches(null) })
    }
    loadSwitches()
    const timer = window.setInterval(loadSwitches, 10000)
    return () => { alive = false; window.clearInterval(timer) }
  }, [token])

  useEffect(() => {
    const onHash = () => { setRoute(parseRoute()); setDrawer(false) }
    window.addEventListener('hashchange', onHash)
    onUnauthorized(() => setToken(null))
    if (token) socket.connect()
    return () => { window.removeEventListener('hashchange', onHash); socket.close() }
  }, [token]) // eslint-disable-line react-hooks/exhaustive-deps

  const login = useCallback((value: string) => { localStorage.setItem('cp_token', value); setToken(value); socket.connect() }, [socket])
  const logout = useCallback(() => { localStorage.removeItem('cp_token'); setToken(null); socket.close() }, [socket])
  /**
   * Satu perubahan switch (dari dialog, setelah POST 200) = satu kenaikan versi
   * = satu muat ulang pada halaman aktif. `setSwitches` tetap dipakai supaya
   * topbar langsung mencerminkan jawaban server.
   */
  const onSwitchesChanged = useCallback((next: SwitchState) => {
    setSwitches(next)
    setDataVersion((v) => v + 1)
  }, [])
  const toggleSidebar = useCallback(() => {
    const next = !collapsed
    setCollapsed(next)
    localStorage.setItem('cp_side_collapsed', next ? '1' : '0')
    document.body.classList.toggle('side-collapsed', next)
  }, [collapsed])
  const page = useMemo(() => {
    switch (route.page) {
      case 'runs': return <Runs refreshToken={dataVersion} />
      case 'trace': return <AgentTrace runId={route.runId!} />
      case 'kanban': return <Kanban />
      case 'findings': return <Findings />
      case 'gate': return <Gate />
      case 'logs': return <LogStream />
      case 'settings': return <Settings />
      default: return <Overview refreshToken={dataVersion} />
    }
  }, [route, dataVersion])
  // Orchestrator: /healthz hanya tahu active/idle; `paused` datang dari
  // scheduler_status dan lebih informatif, jadi menang bila keduanya tersedia.
  // /healthz gagal → `—`, tidak pernah menampilkan status karangan.
  const orchestratorLabel = healthState !== 'ok' || !health
    ? '—'
    : switches?.scheduler_status === 'paused'
      ? 'paused'
      : health.orchestrator?.state ?? '—'
  const orchestratorTone = orchestratorLabel === 'paused' ? 'amber' : orchestratorLabel === 'active' ? 'green' : orchestratorLabel === 'idle' ? 'blue' : ''
  if (!token) return <Login onLogin={login} />
  return (
    <div className={`app-shell${collapsed ? ' side-collapsed' : ''}${drawer ? ' drawer-open' : ''}`}>
      <div className="drawer-backdrop" onClick={() => setDrawer(false)} />
      <Sidebar collapsed={collapsed} page={route.page} health={health} healthState={healthState} />
      <main className="main-shell">
        <header className="topbar">
          <div className="topbar-left">
            <button className="icon-button" aria-label="Toggle sidebar" onClick={() => (window.innerWidth < 900 ? setDrawer((v) => !v) : toggleSidebar())}>◫</button>
            <div className="page-title">{titles[route.page]}</div>
          </div>
          <div className="topbar-right">
            <div className="top-subtitle mono">BH MONITOR</div>
            <span className={`status-pill orchestrator-pill ${orchestratorTone}`} data-testid="orchestrator-state">ORCH: {orchestratorLabel.toUpperCase()}</span>
            <span className={`status-pill ${wsState === 'connected' ? 'badge green' : wsState === 'connecting' ? 'badge amber' : 'badge red'}`}><i className="live-dot" /> WS: {wsState.toUpperCase()}</span>
            <KillSwitch active={switches ? switches.kill_switch_active === 1 : null} onChanged={onSwitchesChanged} />
            <button className="button danger" onClick={logout}>KELUAR</button>
          </div>
        </header>
        <section className="content">{page}</section>
      </main>
    </div>
  )
}
