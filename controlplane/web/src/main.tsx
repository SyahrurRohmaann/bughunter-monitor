import React from 'react'
import ReactDOM from 'react-dom/client'
import { App } from './App'
import './tokens.css'

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
)

// N19: daftarkan service worker (PWA). Hanya di origin http(s) produksi;
// dev server Vite tidak punya /sw.js sehingga didiamkan.
if ('serviceWorker' in navigator && location.protocol.startsWith('http')) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js').catch(() => {})
  })
}
