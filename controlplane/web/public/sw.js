// N19: service worker minimal — cache shell SPA saja. API (/api/*) dan WS
// SELALU jaringan (data harus segar; control plane tidak boleh menyajikan
// status basi). Navigasi fallback ke shell sehingga PWA bisa dibuka offline
// dalam mode "tidak ada koneksi" tanpa menyamarkan kegagalan API.
const SHELL_CACHE = 'bh-shell-v2'
// Sengaja TIDAK meng-cache '/' di install: HTML shell memuat hash asset build
// terbaru, jadi HTML basi = asset basi = UI tak pernah ter-update. Navigasi
// selalu coba jaringan dulu; cache hanya dipakai saat benar-benar offline.
const SHELL_ASSETS = ['/manifest.webmanifest', '/icon-192.svg', '/icon-512.svg']

self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(SHELL_CACHE).then((c) => c.addAll(SHELL_ASSETS)).then(() => self.skipWaiting()))
})

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== SHELL_CACHE).map((k) => caches.delete(k))),
    ).then(() => self.clients.claim()),
  )
})

self.addEventListener('fetch', (event) => {
  const { request } = event
  if (request.method !== 'GET') return
  const url = new URL(request.url)
  if (url.origin !== self.location.origin) return
  if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/ws')) return

  if (request.mode === 'navigate') {
    // Network-first: HTML selalu segar saat online (memicu asset hash terbaru),
    // fallback ke salinan cache '/' terakhir hanya ketika offline.
    event.respondWith(
      fetch(request)
        .then((resp) => {
          const copy = resp.clone()
          caches.open(SHELL_CACHE).then((c) => c.put('/', copy))
          return resp
        })
        .catch(() => caches.match('/').then((r) => r || Response.error())),
    )
    return
  }
  event.respondWith(
    caches.match(request).then((cached) =>
      cached || fetch(request).then((resp) => {
        if (resp.ok && url.pathname.startsWith('/assets/')) {
          const copy = resp.clone()
          caches.open(SHELL_CACHE).then((c) => c.put(request, copy))
        }
        return resp
      }).catch(() => cached || Response.error()),
    ),
  )
})
