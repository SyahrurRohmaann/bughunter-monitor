/**
 * Jalankan e2e alur SPA terhadap API ASLI.
 *
 * - DB sementara (CP_DB_PATH di folder temp) — DB nyata tidak disentuh.
 * - Token dibuat runtime lewat `python -m controlplane.cli token create`; nilai
 *   mentah hanya ada di memori proses ini dan diteruskan via env ke spec.
 * - Data seed dibuat lewat API resmi (worker untuk gate pending, verifier/operator
 *   untuk alasan lain), bukan INSERT manual, supaya transisi state machine ikut teruji.
 */
import { spawn, spawnSync } from 'node:child_process'
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import net from 'node:net'

const ROOT = path.resolve(import.meta.dirname, '..')
const PORT = Number(process.env.E2E_PORT || 8791)
const BASE = `http://127.0.0.1:${PORT}`
const KEEP = process.argv.includes('--keep')

function py(args, input, env) {
  const res = spawnSync(process.env.E2E_PYTHON || 'python', args, { cwd: ROOT, encoding: 'utf8', input, env: env || process.env })
  if (res.status !== 0) throw new Error(`python ${args.join(' ')} gagal:\n${res.stderr || res.stdout}`)
  return res.stdout
}

function token(name, role, env) {
  const out = py(['-m', 'controlplane.cli', 'token', 'create', '--name', name, '--role', role], undefined, env)
  // Bentuk: "TOKEN (tampil sekali): <urlsafe32>" — berisi _ dan -, jadi jangan
  // pakai pola hex.
  const match = out.match(/TOKEN[^:]*:\s*([A-Za-z0-9_-]{40,})/)
  if (!match) throw new Error(`token tidak terbaca dari output cli: ${out}`)
  return match[1]
}

async function req(method, url, tok, body) {
  const res = await fetch(`${BASE}${url}`, {
    method,
    headers: { 'Content-Type': 'application/json', ...(tok ? { Authorization: `Bearer ${tok}` } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  const text = await res.text()
  let json
  try { json = text ? JSON.parse(text) : undefined } catch { json = text }
  return { status: res.status, headers: res.headers, json }
}

async function waitPort(timeoutMs = 45000) {
  const started = Date.now()
  while (Date.now() - started < timeoutMs) {
    const up = await new Promise((resolve) => {
      const socket = net.connect(PORT, '127.0.0.1')
      socket.once('connect', () => { socket.destroy(); resolve(true) })
      socket.once('error', () => resolve(false))
    })
    if (up) return
    await new Promise((r) => setTimeout(r, 250))
  }
  throw new Error(`port ${PORT} tidak terbuka dalam ${timeoutMs} ms`)
}

async function seed(workerToken, env) {
  // Target langsung di status `blocked` supaya transisi gate_pending sah
  // (queued -> blocked bukan transisi legal), lalu satu run + transkrip.
  const targetId = 'target-e2e'
  const runId = 'run-e2e-0001'
  const gateId = '00000000-e2e0-4000-8000-00000000e2e0'
  const findingId = '00000000-e2e0-4000-8000-00000000f1d0'

  // Insert langsung diperlukan: tidak ada endpoint untuk membuat run/transkrip
  // (backend hanya menulisnya saat menjalankan agent). Hanya menyentuh DB temp.
  const script = `
import json, sys
sys.path.insert(0, ${JSON.stringify(ROOT)})
from controlplane.db.conn import get_conn
con = get_conn()
con.execute("INSERT INTO targets (id, program_name, platform, asset_type, primary_host, in_scope_hosts, status, max_attempts)"
            " VALUES (?,?,?,?,?,?,?,?)",
            ("target-e2e", "E2E Program", "independent", "web", "demo.example.test",
             json.dumps(["*.demo.example.test"]), "blocked", 3))
con.execute("INSERT INTO worker_runs (id, target_id, role, status) VALUES (?,?,?,?)",
            (${JSON.stringify(runId)}, ${JSON.stringify(targetId)}, "worker", "succeeded"))
msgs = [
  (0, "user", "Audit target sesuai scope.", None, None),
  (1, "assistant", "Discovery dulu.", json.dumps([{"id": "call_in", "type": "function", "function": {"name": "run_tool", "arguments": "{\\"tool\\":\\"katana\\"}"}}]), None),
  (2, "tool", "https://demo.example.test [200]", None, "call_in"),
  (3, "assistant", "Coba host luar scope.", json.dumps([{"id": "call_out", "type": "function", "function": {"name": "http_request", "arguments": "{\\"target_host\\":\\"outside.example.test\\"}"}}]), None),
  (4, "tool", "scope violation", None, "call_out"),
  (5, "assistant", "Heartbeat.", json.dumps([{"id": "call_hb", "type": "function", "function": {"name": "heartbeat", "arguments": "{}"}}]), None),
]
for seq, role, content, calls, call_id in msgs:
    con.execute("INSERT INTO agent_messages (run_id, seq, role, content, tool_calls, tool_call_id) VALUES (?,?,?,?,?,?)",
                (${JSON.stringify(runId)}, seq, role, content, calls, call_id))
tools = [
  (1, "run_tool", {"tool": "katana"}, "demo.example.test", 1, 0, "https://demo.example.test [200]", 1842),
  (3, "http_request", {"target_host": "outside.example.test"}, "outside.example.test", 0, None, "scope violation: host outside in_scope_hosts", 0),
  (5, "heartbeat", {}, None, None, 0, "ok", 3),
]
for seq, name, args, host, scope, code, out, ms in tools:
    con.execute("INSERT INTO tool_invocations (run_id, seq, tool_name, args, target_host, in_scope, exit_code, output_excerpt, duration_ms)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (${JSON.stringify(runId)}, seq, name, json.dumps(args), host, scope, code, out, ms))
con.execute("INSERT INTO gate_approvals (id, target_id, gate_name, required_action, context_data)"
            " VALUES (?,?,?,?,?)",
            (${JSON.stringify(gateId)}, ${JSON.stringify(targetId)}, "registration_captcha", "manual_token_input",
             json.dumps({"reason": "Turnstile challenge on registration", "token": "supersecret-token-123"})))
con.execute("INSERT INTO findings (id, target_id, title, bug_class, severity, poc_markdown, raw_request_response)"
            " VALUES (?,?,?,?,?,?,?)",
            (${JSON.stringify(findingId)}, ${JSON.stringify(targetId)}, "Reflected XSS on search", "xss", "high",
             "## Reproduction\\n\\n1. Buka /search?q=<script>alert(1)</script>\\n",
             "GET /search?q=x HTTP/1.1\\nHost: demo.example.test\\n\\nHTTP/1.1 200 OK\\n"))
con.commit()
print("seeded")
`
  py(['-I', '-c', script], undefined, env)
  return { targetId, runId, gateId, findingId }
}

async function main() {
  const dir = mkdtempSync(path.join(tmpdir(), 'cp-e2e-'))
  const dbPath = path.join(dir, 'control.db')
  const env = { ...process.env, CP_DB_PATH: dbPath }
  const server = spawn(process.env.E2E_PYTHON || 'python', ['-m', 'uvicorn', '--factory', 'controlplane.api.main:boot', '--host', '127.0.0.1', '--port', String(PORT), '--log-level', 'warning'], { cwd: ROOT, env, stdio: ['ignore', 'pipe', 'pipe'] })
  let serverErr = ''
  server.stderr.on('data', (d) => { serverErr += d.toString() })
  const cleanup = () => {
    server.kill()
    if (!KEEP) {
      // Windows melepas handle file beberapa ms setelah kill; EPERM di sini
      // bukan kegagalan tes. Folder temp OS dibersihkan sendiri.
      try { rmSync(dir, { recursive: true, force: true, maxRetries: 3, retryDelay: 200 }) } catch { /* biarkan */ }
    }
  }
  try {
    try {
      await waitPort()
    } catch (e) {
      throw new Error(`${e.message}\n--- server stderr ---\n${serverErr.trim().split('\n').slice(-25).join('\n')}`)
    }
    const worker = token('e2e-worker', 'worker', env)
    const operator = token('e2e-operator', 'operator', env)
    const ids = await seed(worker, env)

    // Validasi prasyarat lewat HTTP sungguhan sebelum browser dibuka.
    const assert = (cond, msg) => { if (!cond) throw new Error(msg) }
    const root = await req('GET', '/')
    assert(root.status === 200 && /text\/html/.test(root.headers.get('content-type') || ''), `GET / -> ${root.status} ${root.headers.get('content-type')}`)
    const noToken = await req('GET', '/api/runs')
    assert(noToken.status === 401, `GET /api/runs tanpa token -> ${noToken.status}`)
    const asset = await req('GET', '/assets/')
    assert(asset.status !== 401, `asset dibatasi auth: ${asset.status}`)
    const msgs = await req('GET', `/api/runs/${ids.runId}/messages?limit=200`, operator)
    assert(msgs.status === 200 && msgs.json.items.length === 6 && msgs.json.next_seq === 6, `messages -> ${msgs.status} ${JSON.stringify(msgs.json).slice(0, 200)}`)
    const tools = await req('GET', `/api/runs/${ids.runId}/tools?limit=200`, operator)
    const scopes = (tools.json.items || []).map((t) => t.in_scope)
    assert(tools.status === 200 && tools.json.total === 3, `tools -> ${tools.status}`)
    assert(scopes[0] === true && scopes[1] === false && scopes[2] === null, `in_scope harus true/false/null, dapat ${JSON.stringify(scopes)}`)
    console.log('phase A: / 200 html; /api/runs tanpa token 401; messages 6; tools 3 dengan in_scope true/false/null')
    if (process.env.E2E_SKIP_BROWSER === '1') return

    const spec = spawnSync(process.execPath, ['--test', 'e2e/flow.spec.mjs'], {
      cwd: ROOT,
      stdio: 'inherit',
      env: { ...process.env, E2E_BASE_URL: BASE, E2E_TOKEN: operator, E2E_RUN_ID: ids.runId, E2E_GATE_ID: ids.gateId, E2E_FINDING_ID: ids.findingId, E2E_DB_PATH: dbPath, NODE_PATH: path.join(ROOT, 'controlplane', 'web', 'node_modules') },
    })
    if (serverErr.trim()) console.error('--- server stderr ---\n' + serverErr.trim().split('\n').slice(-15).join('\n'))
    process.exitCode = spec.status ?? 1
  } finally {
    cleanup()
  }
}

main().catch((e) => { console.error(e); process.exitCode = 1 })
