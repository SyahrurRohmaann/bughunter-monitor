/**
 * E2E alur terpadu SPA <-> API asli (tanpa screenshot).
 *
 * Prasyarat: server dijalankan oleh `e2e/run.mjs` dengan CP_DB_PATH sementara;
 * token dibuat saat runtime lewat `cli token create` (tidak pernah ditulis ke file).
 *
 * Alur: login token -> #/runs -> transkrip run -> #/gate -> resolve gate ->
 *       #/findings -> drawer laporan -> log stream reconnect + resume.
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { DatabaseSync } from 'node:sqlite'

const require = createRequire(import.meta.url)
const { chromium } = require('playwright-core')

const BASE = process.env.E2E_BASE_URL || 'http://127.0.0.1:8791'
const TOKEN = process.env.E2E_TOKEN
const CHROME = process.env.E2E_CHROME || 'C:/Program Files/Google/Chrome/Application/chrome.exe'
const RUN_ID = process.env.E2E_RUN_ID || 'run-e2e-0001'
const GATE_ID = process.env.E2E_GATE_ID
const FINDING_ID = process.env.E2E_FINDING_ID

let browser
let page

test.before(async () => {
  assert.ok(TOKEN, 'E2E_TOKEN wajib diisi oleh run.mjs')
  browser = await chromium.launch({ executablePath: CHROME, headless: true })
  page = await browser.newPage({ viewport: { width: 1440, height: 900 } })
  page.setDefaultTimeout(15000)
  if (process.env.E2E_DEBUG === '1') {
    page.on('console', (m) => console.error(`[browser:${m.type()}]`, m.text()))
    page.on('pageerror', (e) => console.error('[pageerror]', e.message))
    page.on('requestfailed', (r) => console.error('[reqfail]', r.url(), r.failure()?.errorText))
    page.on('response', (r) => { if (r.status() >= 400) console.error('[http]', r.status(), r.request().method(), r.url()) })
  }
})

test.after(async () => { await browser?.close() })

test('tanpa token: shell SPA tetap dimuat, /api/* tetap 401', async () => {
  const res = await page.goto(`${BASE}/#/overview`)
  assert.equal(res?.status(), 200)
  assert.match(res?.headers()['content-type'] || '', /text\/html/)
  await page.waitForSelector('form, input, [data-testid="login"]', { timeout: 15000 })
})

test('login token -> #/runs -> transkrip run asli', async () => {
  await page.goto(`${BASE}/#/login`)
  await page.evaluate((t) => localStorage.setItem('cp_token', t), TOKEN)
  // Hash-only goto adalah navigasi same-document: React tidak remount, jadi
  // token di localStorage tidak pernah dibaca ulang. Reload = perilaku nyata
  // saat pengguna membuka dashboard dengan sesi tersimpan.
  await page.reload()
  await page.goto(`${BASE}/#/runs`)
  await page.waitForSelector('table', { timeout: 15000 })
  const row = page.locator('tr', { hasText: RUN_ID }).first()
  await row.waitFor()
  // Buka transkrip: klik baris atau tautan ke #/runs/<id>.
  const link = page.locator(`a[href="#/runs/${RUN_ID}"]`).first()
  if (await link.count()) await link.click()
  else await row.click()
  await page.waitForSelector('[data-testid="trace-run-id"]')
  assert.equal(await page.textContent('[data-testid="trace-run-id"]'), RUN_ID)

  // Baris out-of-scope wajib benar-benar merah (kelas + warna latar).
  const outside = page.locator('.trace-row.out-of-scope').first()
  await outside.waitFor()
  assert.match(await outside.textContent(), /OUT OF SCOPE/)
  const bg = await outside.evaluate((el) => getComputedStyle(el).backgroundColor)
  assert.notEqual(bg, 'rgba(0, 0, 0, 0)', 'baris luar-scope harus punya latar, bukan teks merah saja')

  // in_scope null: tidak boleh diberi penanda pelanggaran.
  const nullRows = page.locator('.trace-row[data-in-scope="null"]')
  const nullCount = await nullRows.count()
  if (nullCount > 0) {
    assert.equal(await nullRows.first().locator('.badge.red', { hasText: 'OUT OF SCOPE' }).count(), 0)
    assert.equal(await nullRows.first().evaluate((el) => el.classList.contains('out-of-scope')), false)
  }
  assert.equal(await page.locator('.trace-row[data-in-scope="false"]').count(), await page.locator('.trace-row.out-of-scope').count())
})

test('sidebar: target/pid berasal dari /healthz, bukan data karangan', async () => {
  // DB e2e sengaja punya target `demo.example.test` TAPI tidak punya worker
  // berstatus running. Sidebar tidak boleh menampilkan host target sebagai
  // "target aktif", dan tidak boleh mengarang pid (N9 Bug A).
  await page.goto(`${BASE}/#/overview`)
  const sidebar = page.locator('.sidebar')
  await sidebar.waitFor()
  await page.waitForSelector('.scope-card[data-health="ok"]', { timeout: 15000 })

  const text = await sidebar.innerText()
  assert.ok(!text.includes('demo.example.test'), `sidebar memuat host karangan: ${text}`)
  assert.ok(!text.includes('pid 1420'), `sidebar memuat pid karangan: ${text}`)

  // Tidak ada worker running -> label eksplisit, dot tidak hijau.
  assert.equal((await page.locator('[data-testid="sidebar-target"]').innerText()).trim(), 'Tidak ada worker aktif')
  const footer = (await page.locator('[data-testid="sidebar-footer"]').innerText()).trim()
  assert.match(footer, /idle|—/, `footer harus menyebut idle atau —, dapat: ${footer}`)

  const dotColor = await page.locator('.scope-dot').evaluate((el) => getComputedStyle(el).backgroundColor)
  assert.equal(dotColor, 'rgb(160, 160, 160)', `dot harus --dim saat idle, dapat ${dotColor}`)
  const footDot = await page.locator('.footer-dot').evaluate((el) => getComputedStyle(el).backgroundColor)
  assert.equal(footDot, 'rgb(160, 160, 160)', `footer-dot harus --dim saat idle, dapat ${footDot}`)

  // Collapsed: label teks hilang, tapi setiap nav item tetap punya aria-label.
  await page.locator('.icon-button[aria-label="Toggle sidebar"]').click()
  await page.waitForSelector('.app-shell.side-collapsed')
  const items = page.locator('.sidebar .nav-item')
  const count = await items.count()
  assert.ok(count >= 5, `nav item kurang: ${count}`)
  for (let i = 0; i < count; i += 1) {
    const label = await items.nth(i).getAttribute('aria-label')
    assert.ok(label && label.trim().length > 0, `nav item #${i} tanpa aria-label saat collapsed`)
  }
  // Rail 64px: tidak ada elemen yang meluber keluar.
  const box = await page.locator('.sidebar').evaluate((el) => ({ width: el.getBoundingClientRect().width, scroll: el.scrollWidth }))
  assert.ok(box.width <= 66, `rail collapsed harus ±64px, dapat ${box.width}`)
  assert.ok(box.scroll <= box.width + 1, `isi sidebar meluber: scrollWidth ${box.scroll} > width ${box.width}`)
  await page.locator('.icon-button[aria-label="Toggle sidebar"]').click()
  await page.waitForFunction(() => !document.querySelector('.app-shell.side-collapsed'))

  // /healthz gagal -> semua nilai status jadi `—`, bukan nilai lama/karangan.
  await page.route('**/healthz', (route) => route.abort())
  try {
    await page.reload()
    await page.waitForSelector('.scope-card[data-health="error"]', { timeout: 15000 })
    assert.equal((await page.locator('[data-testid="sidebar-target"]').innerText()).trim(), '—')
    assert.equal((await page.locator('[data-testid="sidebar-footer"]').innerText()).trim(), '—')
    const errDot = await page.locator('.scope-dot').evaluate((el) => getComputedStyle(el).backgroundColor)
    assert.notEqual(errDot, 'rgb(76, 195, 138)', 'dot tidak boleh hijau saat /healthz gagal')
    // Topbar juga tidak boleh mengarang status orchestrator (docs §5.1).
    assert.equal((await page.locator('[data-testid="orchestrator-state"]').innerText()).trim(), 'ORCH: —')
  } finally {
    await page.unroute('**/healthz')
  }
})

test('overview: panel "Run aktif" & "Gate menunggu" memakai data nyata / empty state', async () => {
  // Dijalankan sebelum gate e2e di-resolve: DB seed punya satu gate pending dan
  // TIDAK punya run `running`. Panel tidak boleh mengarang baris.
  await page.goto(`${BASE}/#/overview`)
  await page.waitForSelector('.overview-cols-row', { timeout: 15000 })
  const row = page.locator('.overview-cols-row')
  const text = await row.innerText()
  assert.ok(text.includes('Run aktif') && text.includes('Gate menunggu'), `panel overview hilang: ${text}`)
  assert.match(text, /Tidak ada run berstatus running/, 'run kosong wajib empty state, bukan baris karangan')
  assert.match(text, /registration_captcha/, 'gate pending dari DB harus tampil')
  assert.match(text, /manual_token_input/)
})

test('#/gate: resolve dengan field sensitif ter-mask, daftar refresh tanpa reload', async () => {
  await page.goto(`${BASE}/#/gate`)
  const row = page.locator(`tr[data-gate-id="${GATE_ID}"]`)
  await row.waitFor()
  await row.getByRole('button', { name: 'RESOLVE' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.waitFor()
  const ctx = await dialog.locator('[data-testid="gate-context"]').textContent()
  assert.ok(!ctx.includes('supersecret'), 'nilai rahasia tidak boleh dirender')
  assert.ok(ctx.includes('••••••••'), 'nilai rahasia harus ter-mask')
  await dialog.getByRole('button', { name: 'Simpan keputusan' }).click()
  // Tanpa page.reload(): baris harus hilang karena daftar di-refresh.
  await page.waitForFunction((id) => !document.querySelector(`tr[data-gate-id="${id}"]`), GATE_ID)
})

test('#/findings: buka drawer laporan ter-render + bukti mentah', async () => {
  await page.goto(`${BASE}/#/findings`)
  const row = page.locator(`tr[data-finding-id="${FINDING_ID}"]`)
  await row.waitFor()
  await row.click()
  const drawer = page.getByRole('dialog')
  await drawer.waitFor()
  assert.match(await drawer.textContent(), /Laporan/)
  assert.ok((await drawer.locator('.markdown h2, .markdown h1, .markdown p').count()) > 0, 'markdown ter-render')
  assert.match(await drawer.locator('.raw-box').first().textContent(), /HTTP\/1\.1/)
})

test('log stream: titik status hanya hijau saat tersambung, reconnect + resume menutup celah', async () => {
  await page.goto(`${BASE}/#/logs`)
  const stream = page.locator('[data-testid="log-stream"]')
  await stream.waitFor()
  const dot = page.locator('.live-dot.on')
  await dot.waitFor({ timeout: 20000 })
  const before = await page.locator('[data-event-id]').count()
  assert.ok(before > 0, 'backlog awal terbaca lewat REST')

  // Putus paksa: dot harus padam (bukan tetap hijau karena status palsu).
  await page.evaluate(() => window.__cpLogSocket?.disconnect())
  await page.locator('.live-dot.on').waitFor({ state: 'detached', timeout: 10000 }).catch(() => {})
  await page.waitForFunction(() => !document.querySelector('.live-dot.on'), null, { timeout: 10000 })

  // Sementara putus, event baru masuk ke DB (dibuat di luar browser).
  await fetch(`${BASE}/api/telemetry/event`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${TOKEN}` },
    body: JSON.stringify({ agent_id: 'e2e', event_type: 'agent.step', severity: 'warn', payload: { marker: 'gap-probe' }, target_id: 'target-e2e' }),
  })

  // Reconnect otomatis + resume: dot hijau lagi dan event celah muncul.
  await page.waitForFunction(() => !!document.querySelector('.live-dot.on'), null, { timeout: 20000 })
  await page.waitForFunction(() => document.body.innerText.includes('gap-probe'), null, { timeout: 20000 })
  await page.locator('.segmented').getByText('warn', { exact: true }).click()
  await page.waitForFunction(() => {
    const lines = [...document.querySelectorAll('.log-line')]
    return lines.length > 0 && lines.every((l) => l.textContent.includes('WARN'))
  })
})

/**
 * Kill switch — docs §5.1 "Global Kill-Switch Button (Red toggle dengan
 * proteksi konfirmasi)". DB e2e tidak punya run `running` (seed hanya
 * `succeeded`), jadi mengaktifkan switch tidak mematikan proses apa pun.
 */
async function switches() {
  const res = await fetch(`${BASE}/api/control/switches`, { headers: { Authorization: `Bearer ${TOKEN}` } })
  assert.equal(res.status, 200, `/api/control/switches -> ${res.status}`)
  return res.json()
}

/**
 * Ubah kill switch lewat dialog UI sungguhan (bukan fetch), karena N11 justru
 * menguji efek samping UI-nya. `want` = true mengaktifkan (KILL), false
 * menonaktifkan (UNLOCK).
 */
async function toggleKillSwitch(page, want) {
  const button = page.locator('[data-testid="kill-switch"]')
  await button.waitFor()
  const label = (await button.innerText()).trim()
  const active = label === 'KILL AKTIF'
  assert.equal(active, !want, `prasyarat switch: diharapkan active=${!want}, tombol "${label}"`)
  await button.click()
  const dialog = page.getByRole('dialog')
  await dialog.waitFor()
  await page.locator('[data-testid="kill-confirm-input"]').fill(want ? 'KILL' : 'UNLOCK')
  const [response] = await Promise.all([
    page.waitForResponse((r) => r.url().endsWith('/api/control/switch') && r.request().method() === 'POST'),
    page.locator('[data-testid="kill-confirm-submit"]').click(),
  ])
  assert.equal(response.status(), 200, `POST /api/control/switch -> ${response.status()}`)
  await page.waitForFunction(() => !document.querySelector('[role="dialog"]'))
  const expected = want ? 'KILL AKTIF' : 'KILL SWITCH'
  await page.waitForFunction(
    (t) => (document.querySelector('[data-testid="kill-switch"]')?.textContent || '').trim() === t,
    expected,
  )
  return response
}

/**
 * Seed satu target + satu run `running` ke DB temp yang sama dengan server.
 * Tidak ada endpoint HTTP untuk membuat run (backend hanya menulisnya saat
 * menjalankan agent), jadi insert langsung — pola yang sama dengan run.mjs.
 * DB e2e adalah salinan temp; DB nyata tidak disentuh.
 */
function seedRunningRun(runId, targetId, pid) {
  const dbPath = process.env.E2E_DB_PATH
  assert.ok(dbPath, 'E2E_DB_PATH wajib diisi oleh run.mjs')
  const db = new DatabaseSync(dbPath)
  try {
    db.exec('PRAGMA busy_timeout=5000')
    db.prepare(
      'INSERT INTO targets (id, program_name, platform, asset_type, primary_host, in_scope_hosts, status, max_attempts)'
      + ' VALUES (?,?,?,?,?,?,?,?)',
    ).run(targetId, 'Killswitch Program', 'independent', 'web', `${targetId}.example.test`,
      JSON.stringify([`*.${targetId}.example.test`]), 'active', 3)
    // `pid` NULL = spawn belum selesai. Tes N12 butuh pid nyata untuk membuktikan
    // footer sidebar berhenti menyebutkannya setelah run dibunuh. `pgid` sengaja
    // tetap NULL supaya backend tidak mengirim sinyal ke grup proses host.
    db.prepare('INSERT INTO worker_runs (id, target_id, role, status, pid) VALUES (?,?,?,?,?)')
      .run(runId, targetId, 'worker', 'running', pid ?? null)
  } finally {
    db.close()
  }
}

/** Status satu run di DB (sumber kebenaran), untuk memastikan backend ikut berubah. */
function runStatus(runId) {
  const db = new DatabaseSync(process.env.E2E_DB_PATH)
  try {
    const row = db.prepare('SELECT status FROM worker_runs WHERE id = ?').get(runId)
    return row ? row.status : null
  } finally {
    db.close()
  }
}

async function topbar(page) {
  await page.goto(`${BASE}/#/overview`)
  // Reload penuh: dialog kill switch adalah state komponen di dalam App, dan
  // navigasi hash-only tidak me-remount App — tanpa reload, dialog dari tes
  // sebelumnya bisa masih terbuka dan menutupi topbar.
  await page.reload()
  const button = page.locator('[data-testid="kill-switch"]')
  await button.waitFor({ timeout: 15000 })
  return button
}

test('kill switch: tombol KILL SWITCH ada di topbar (Global Control Header)', async () => {
  const button = await topbar(page)
  assert.equal((await button.innerText()).trim(), 'KILL SWITCH')
  const bg = await button.evaluate((el) => getComputedStyle(el).backgroundColor)
  assert.notEqual(bg, 'rgba(0, 0, 0, 0)', 'tombol kill switch harus punya latar merah, bukan transparan')
  const box = await button.evaluate((el) => ({ w: el.getBoundingClientRect().width, h: el.getBoundingClientRect().height }))
  assert.ok(box.h >= 34 && box.w >= 34, `target sentuh kill switch < 34px: ${JSON.stringify(box)}`)
  // Status orchestrator nyata dari /healthz + scheduler_status (docs §5.1).
  const orch = page.locator('[data-testid="orchestrator-state"]')
  await orch.waitFor()
  assert.equal((await orch.innerText()).trim(), 'ORCH: IDLE', 'DB e2e tanpa worker running -> healthz idle')
  // Topbar bertambah isi; tidak boleh memicu scroll horizontal di 1440px.
  const doc = await page.evaluate(() => ({ scroll: document.documentElement.scrollWidth, client: document.documentElement.clientWidth }))
  assert.ok(doc.scroll <= doc.client + 1, `topbar meluber: scrollWidth ${doc.scroll} > ${doc.client}`)
})

test('kill switch: klik membuka dialog konfirmasi, bukan langsung mengirim', async () => {
  const before = await switches()
  assert.equal(before.kill_switch_active, 0, 'prasyarat: kill switch harus nonaktif')
  const button = await topbar(page)
  await button.click()
  const dialog = page.getByRole('dialog')
  await dialog.waitFor()
  assert.match(await dialog.innerText(), /KILL/, 'dialog wajib menyebut kata konfirmasi KILL')
  // Klik membuka dialog saja: state backend belum boleh berubah.
  assert.equal((await switches()).kill_switch_active, 0)
})

test('kill switch: tombol konfirmasi disabled sampai teks tepat KILL diketik', async () => {
  const button = await topbar(page)
  await button.click()
  const dialog = page.getByRole('dialog')
  await dialog.waitFor()
  const submit = page.locator('[data-testid="kill-confirm-submit"]')
  const input = page.locator('[data-testid="kill-confirm-input"]')
  assert.equal(await submit.isDisabled(), true, 'konfirmasi harus disabled tanpa input')

  for (const wrong of ['kill', 'KILL ', 'KIL', 'KILLX']) {
    await input.fill(wrong)
    assert.equal(await submit.isDisabled(), true, `konfirmasi tidak boleh aktif untuk ${JSON.stringify(wrong)}`)
  }
  await input.fill('KILL')
  assert.equal(await submit.isDisabled(), false, 'konfirmasi wajib aktif setelah KILL diketik')
})

test('kill switch: setelah KILL diketik, konfirmasi mengirim request dan status berubah', async () => {
  const button = await topbar(page)
  await button.click()
  await page.locator('[data-testid="kill-confirm-input"]').fill('KILL')
  const [response] = await Promise.all([
    page.waitForResponse((r) => r.url().endsWith('/api/control/switch') && r.request().method() === 'POST'),
    page.locator('[data-testid="kill-confirm-submit"]').click(),
  ])
  assert.equal(response.status(), 200, `POST /api/control/switch -> ${response.status()}`)
  const body = JSON.parse(response.request().postData() || '{}')
  assert.equal(body.key, 'kill_switch_active')
  assert.equal(body.value, 1)
  assert.equal(body.confirm, true, 'backend menolak tanpa confirm:true (400 confirm_required)')

  // Dialog tertutup hanya setelah server menjawab; tombol topbar menunjukkan
  // keadaan aktif dan backend benar-benar berubah.
  await page.waitForFunction(() => !document.querySelector('[role="dialog"]'))
  await page.waitForFunction(() => (document.querySelector('[data-testid="kill-switch"]')?.textContent || '').includes('KILL AKTIF'))
  assert.equal((await switches()).kill_switch_active, 1)

  // Kembalikan keadaan: nonaktifkan lewat UI (konfirmasi UNLOCK) supaya tes lain
  // tidak mewarisi kill switch aktif.
  await page.locator('[data-testid="kill-switch"]').click()
  await page.getByRole('dialog').waitFor()
  await page.locator('[data-testid="kill-confirm-input"]').fill('UNLOCK')
  await page.locator('[data-testid="kill-confirm-submit"]').click()
  await page.waitForFunction(() => !document.querySelector('[role="dialog"]'))
  assert.equal((await switches()).kill_switch_active, 0, 'UNLOCK harus mengembalikan kill switch ke 0')
})

/**
 * N11 — Overview wajib membaca ulang datanya setelah kill switch berubah,
 * tanpa reload halaman dan tanpa polling tambahan.
 *
 * Bukti yang diuji (bukan sekadar "tampilan berubah"):
 *   1. sebelum switch: kartu RUN AKTIF = 1 dan panel memuat id run;
 *   2. setelah KILL: kartu 0, panel empty state, topbar KILL AKTIF, dan DB
 *      mencatat run `killed` (backend memang membunuhnya);
 *   3. permintaan `GET /api/runs?status=running` terjadi SETELAH POST switch
 *      dijawab 200, dan hanya SEKALI (satu perubahan = satu reload);
 *   4. setelah UNLOCK: Overview ikut membaca ulang, state konsisten;
 *   5. halaman tidak pernah di-reload (penanda `window` bertahan).
 */
test('N11: overview refresh setelah kill switch aktif/nonaktif, tanpa reload', async () => {
  const liveRun = 'run-e2e-live'
  const liveTarget = 'target-live'
  seedRunningRun(liveRun, liveTarget)
  assert.equal(runStatus(liveRun), 'running', 'seed run running harus tersimpan')

  await page.goto(`${BASE}/#/overview`)
  await page.reload()
  // Selektor berbasis teks yang terlihat operator — bukan testid internal —
  // supaya tes ini sahih baik pada kode lama maupun yang diperbaiki.
  const cardValue = () => page.evaluate(() => {
    const card = [...document.querySelectorAll('.stat-card')].find((el) => (el.querySelector('small')?.textContent || '').trim() === 'RUN AKTIF')
    return (card?.querySelector('strong')?.textContent || '').trim()
  })
  const panelText = () => page.evaluate(() => {
    const panel = [...document.querySelectorAll('section.panel')].find((el) => (el.querySelector('h3')?.textContent || '').trim() === 'Run aktif')
    return panel?.textContent || ''
  })
  await page.waitForFunction(() => [...document.querySelectorAll('.stat-card small')].some((el) => el.textContent.trim() === 'RUN AKTIF'))
  await page.waitForFunction(() => {
    const card = [...document.querySelectorAll('.stat-card')].find((el) => (el.querySelector('small')?.textContent || '').trim() === 'RUN AKTIF')
    return (card?.querySelector('strong')?.textContent || '').trim() === '1'
  })
  assert.match(await panelText(), new RegExp(liveRun), 'panel "Run aktif" harus memuat run yang berjalan')

  // Penanda anti-reload: dihapus oleh navigasi/reload penuh.
  await page.evaluate(() => { window.__n11Marker = 'alive' })

  // Rekam urutan jaringan selama interaksi: POST switch vs GET run.
  const order = []
  const runsRequests = []
  const onResponse = (r) => {
    if (r.url().endsWith('/api/control/switch') && r.request().method() === 'POST') order.push('switch')
    if (r.url().includes('/api/runs?status=running')) order.push('runs')
  }
  const onRequest = (r) => { if (r.url().includes('/api/runs?status=running')) runsRequests.push(r.url()) }
  page.on('response', onResponse)
  page.on('request', onRequest)
  try {
    const before = runsRequests.length
    await toggleKillSwitch(page, true)
    // Beri UI kesempatan jujur untuk refresh (bukan menunggu selektor yang
    // disembunyikan bug): verifikasi berikutnya HARUS gagal pada kode basi.
    await page.waitForTimeout(1500)

    assert.equal(runStatus(liveRun), 'killed', 'backend harus menandai run killed')
    assert.equal(await cardValue(), '0', 'kartu RUN AKTIF basi: run sudah dibunuh server tapi kartu tidak turun')
    assert.match(await panelText(), /Tidak ada run berstatus running/, 'panel harus empty state, bukan baris run lama')
    assert.equal((await page.locator('[data-testid="kill-switch"]').innerText()).trim(), 'KILL AKTIF')
    assert.equal(runsRequests.length - before, 1, 'satu perubahan switch = satu reload Overview')
    assert.deepEqual(order, ['switch', 'runs'], 'GET run harus SETELAH POST switch dijawab, bukan sebelumnya')

    // UNLOCK: Overview juga membaca ulang; run tetap killed (tidak dihidupkan).
    const beforeUnlock = runsRequests.length
    await toggleKillSwitch(page, false)
    await page.waitForTimeout(800)
    assert.equal(runsRequests.length - beforeUnlock, 1, 'UNLOCK juga memicu tepat satu reload Overview')
    assert.equal(await cardValue(), '0', 'kartu tetap 0: run yang killed tidak kembali running')
    assert.match(await panelText(), /Tidak ada run berstatus running/)
    assert.equal((await page.locator('[data-testid="kill-switch"]').innerText()).trim(), 'KILL SWITCH')
    assert.equal(runStatus(liveRun), 'killed')

    // Tidak ada reload halaman di sepanjang tes.
    assert.equal(await page.evaluate(() => window.__n11Marker), 'alive', 'halaman tidak boleh di-reload')
  } finally {
    page.off('response', onResponse)
    page.off('request', onRequest)
  }
})

/**
 * N11 bagian 3 — #/runs juga menampilkan status run, dan kill switch ada di
 * topbar yang terlihat di SEMUA halaman. Jadi operator bisa mengaktifkannya
 * saat sedang berada di #/runs; daftar harus ikut membaca ulang (mount saja
 * tidak menolong karena halaman tidak di-remount).
 */
test('N11: daftar #/runs ikut refresh setelah kill switch, tanpa pindah halaman', async () => {
  const runId = 'run-e2e-runs'
  seedRunningRun(runId, 'target-runs')
  assert.equal(runStatus(runId), 'running')

  await page.goto(`${BASE}/#/runs`)
  await page.reload()
  const rowStatus = () => page.evaluate((id) => {
    const link = document.querySelector(`a[href="#/runs/${id}"]`)
    const row = link?.closest('tr')
    return (row?.querySelector('.badge')?.textContent || '').trim()
  }, runId)
  await page.waitForFunction((id) => !!document.querySelector(`a[href="#/runs/${id}"]`), runId)
  assert.equal(await rowStatus(), 'running', 'prasyarat: run tampil sebagai running')
  await page.evaluate(() => { window.__n11RunsMarker = 'alive' })

  await toggleKillSwitch(page, true)
  await page.waitForFunction((id) => {
    const row = document.querySelector(`a[href="#/runs/${id}"]`)?.closest('tr')
    return (row?.querySelector('.badge')?.textContent || '').trim() === 'killed'
  }, runId, { timeout: 15000 })

  assert.equal(await rowStatus(), 'killed', 'daftar #/runs basi: run dibunuh server tapi badge tetap running')
  assert.equal(runStatus(runId), 'killed')
  assert.equal(await page.evaluate(() => window.__n11RunsMarker), 'alive', 'halaman tidak boleh di-reload')

  await toggleKillSwitch(page, false)
  assert.equal(await rowStatus(), 'killed', 'UNLOCK tidak menghidupkan kembali run yang sudah killed')
  assert.equal((await switches()).kill_switch_active, 0, 'kembalikan switch ke 0 supaya tes lain bersih')
})

/**
 * N12 — Sidebar wajib ikut membaca ulang /healthz setelah kill switch berubah.
 *
 * N11 memperbaiki Overview & Runs; sidebar masih memegang hasil fetch /healthz
 * saat mount, jadi setelah run dibunuh server ia tetap menampilkan dot HIJAU dan
 * `worker pid <pid>` milik run yang sudah `killed` — sinyal "masih ada worker"
 * tepat pada momen paling kritis.
 *
 * Yang diuji (tanpa reload, tanpa menunggu polling 10 dtk):
 *   1. sebelum switch: `data-workers="1"`, footer memuat `worker pid <pid>`,
 *      `.scope-dot` tanpa kelas `idle`;
 *   2. setelah KILL: `data-workers="0"`, footer tak lagi menyebut pid,
 *      `.scope-dot` punya kelas `idle`, dan topbar tetap `KILL AKTIF`.
 */
test('N12: sidebar refresh target/worker setelah kill switch, tanpa reload', async () => {
  const liveRun = 'run-e2e-sidebar'
  const liveTarget = 'target-sidebar'
  const livePid = 4242
  seedRunningRun(liveRun, liveTarget, livePid)
  assert.equal(runStatus(liveRun), 'running', 'seed run running harus tersimpan')

  await page.goto(`${BASE}/#/overview`)
  await page.reload()
  const card = page.locator('.scope-card')
  await page.waitForSelector('.scope-card[data-health="ok"]', { timeout: 15000 })

  // Prasyarat: sidebar benar-benar melihat worker yang running.
  await page.waitForFunction(() => document.querySelector('.scope-card')?.getAttribute('data-workers') === '1', null, { timeout: 15000 })
  const footerText = () => page.locator('[data-testid="sidebar-footer"]').innerText().then((t) => t.trim())
  assert.match(await footerText(), new RegExp(`worker pid ${livePid}`), 'footer harus menyebut pid worker yang running')
  assert.equal(
    await card.evaluate((el) => el.querySelector('.scope-dot')?.classList.contains('idle')),
    false,
    'dot hijau wajib menyala selama ada worker running',
  )

  await page.evaluate(() => { window.__n12Marker = 'alive' })

  await toggleKillSwitch(page, true)
  // Jendela 4 dtk sengaja lebih pendek dari polling /healthz 10 dtk: lolosnya
  // asersi ini membuktikan refresh dipicu perubahan switch, bukan timer.
  await page.waitForFunction(() => document.querySelector('.scope-card')?.getAttribute('data-workers') === '0', null, { timeout: 4000 })
    .catch(() => { throw new Error('sidebar basi: data-workers tetap 1 setelah kill switch (fetch /healthz tidak ikut dataVersion)') })

  assert.equal(runStatus(liveRun), 'killed', 'backend harus menandai run killed')
  assert.doesNotMatch(await footerText(), /worker pid/, 'footer masih menyebut pid run yang sudah dibunuh')
  assert.match(await footerText(), /orchestrator idle|—/, 'footer harus idle atau — setelah tidak ada worker')
  assert.equal(
    await card.evaluate((el) => el.querySelector('.scope-dot')?.classList.contains('idle')),
    true,
    'dot harus padam (idle) setelah run dibunuh kill switch',
  )
  assert.equal((await page.locator('[data-testid="kill-switch"]').innerText()).trim(), 'KILL AKTIF')
  assert.equal(await page.evaluate(() => window.__n12Marker), 'alive', 'halaman tidak boleh di-reload')

  // Kembalikan switch ke 0 supaya tes/inspeksi berikutnya bersih.
  await toggleKillSwitch(page, false)
  assert.equal((await switches()).kill_switch_active, 0)
})
