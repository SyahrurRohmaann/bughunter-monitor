import { useState } from 'react'
import { login } from '../api'

// N18: panel login username + password (pengganti panel token mentah).
// Respons POST /api/auth/login memuat session token sekali; disimpan ke
// cp_token oleh onLogin — localStorage tetap, socket.io tetap.
export function Login({ onLogin }: { onLogin: (token: string) => void }) {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  async function submit(event: React.FormEvent) {
    event.preventDefault()
    if (!username.trim() || !password) { setError('Username dan password wajib diisi.'); return }
    setBusy(true); setError('')
    try {
      const out = await login(username.trim(), password)
      onLogin(out.token)
    } catch (err: any) {
      setError(err?.code === 'too_many_attempts'
        ? 'Terlalu banyak percobaan gagal. Coba lagi nanti.'
        : 'Username atau password salah')
    } finally { setBusy(false) }
  }
  return <main className="login-page"><form className="login-card panel" onSubmit={submit}><div className="brand-mark">BH</div><h1>BH Monitor</h1><p>Masuk dengan akun operator.</p><label htmlFor="username">Username</label><input id="username" className="input" autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} placeholder="operator" /><label htmlFor="password">Password</label><input id="password" className="input" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />{error && <div className="error-text">{error}</div>}<button className="button primary" type="submit" disabled={busy}>{busy ? 'Memproses…' : 'Masuk'}</button></form></main>
}
