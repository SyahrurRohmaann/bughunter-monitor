import { useState } from 'react'

export function Login({ onLogin }: { onLogin: (token: string) => void }) {
  const [token, setToken] = useState('')
  const [error, setError] = useState('')
  function submit(event: React.FormEvent) {
    event.preventDefault()
    if (!token.trim()) { setError('Token wajib diisi.'); return }
    onLogin(token.trim())
  }
  return <main className="login-page"><form className="login-card panel" onSubmit={submit}><div className="brand-mark">BH</div><h1>BH Monitor</h1><p>Masukkan token operator untuk melanjutkan.</p><label htmlFor="token">Token API</label><input id="token" className="input" type="password" autoComplete="off" value={token} onChange={(e) => setToken(e.target.value)} placeholder="cp_…" />{error && <div className="error-text">{error}</div>}<button className="button primary" type="submit">Masuk</button></form></main>
}
