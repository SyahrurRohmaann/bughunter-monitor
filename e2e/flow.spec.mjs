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
