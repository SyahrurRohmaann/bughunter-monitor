// Stub data untuk verifikasi UI saat endpoint transkrip (N3/N4) belum ada di cabang ini.
// Bentuk respons PERSIS kontrak docs/04-api-spec.md §3–§5 (kode menang bila berbeda).
//
// Hanya aktif di dev: `?mock=1` diabaikan pada build produksi — pengunjung yang
// menemukan parameter itu tidak bokeh ditayangkan data palsu.
export const mockEnabled =
  import.meta.env.DEV &&
  (import.meta.env.VITE_MOCK === '1' ||
   new URLSearchParams(location.search).get('mock') === '1')

export const mockHealth = {
  status: 'ok', db: 'ok',
  orchestrator: { state: 'active', pid: 4321, workers: [{ run_id: 'run-7c9e', target_id: 't-demo', pid: 1420, pgid: 1420 }] },
  version: '0.1.0',
}

export const mockRuns = [
  { id: 'run-7c9e', target_id: 't-demo', role: 'worker', status: 'running', pid: 1420, pgid: 1420, exit_code: null, started_at: '2026-11-25T08:12:00Z', last_heartbeat_at: '2026-11-25T08:14:10Z', ended_at: null, end_reason: null },
  { id: 'run-6b2a', target_id: 't-demo', role: 'worker', status: 'completed', pid: 1318, pgid: 1318, exit_code: 0, started_at: '2026-11-25T07:00:00Z', last_heartbeat_at: '2026-11-25T07:41:00Z', ended_at: '2026-11-25T07:41:00Z', end_reason: 'success' },
]

export const mockTargets = [
  { id: 't-demo', program_name: 'Demo Program', platform: 'hackerone', asset_type: 'web', primary_host: 'demo.example.test', in_scope_hosts: ['*.demo.example.test'], status: 'active', login_required: 0, login_gate_note: null, attempt_count: 1, max_attempts: 3, last_attempt_at: '2026-11-25T08:12:00Z', created_at: '2026-11-24T10:00:00Z', updated_at: '2026-11-25T08:12:00Z', areas_total: 4, areas_closed: 2, progress_pct: 50, pending_gate_id: null },
  { id: 't-queued', program_name: 'Queue Program', platform: 'bugcrowd', asset_type: 'web', primary_host: 'queue.example.test', in_scope_hosts: ['queue.example.test'], status: 'queued', login_required: 0, login_gate_note: null, attempt_count: 0, max_attempts: 3, last_attempt_at: null, created_at: '2026-11-24T11:00:00Z', updated_at: '2026-11-24T11:00:00Z', areas_total: 0, areas_closed: 0, progress_pct: 0, pending_gate_id: null },
  { id: 't-blocked', program_name: 'Gate Program', platform: 'vdp', asset_type: 'web', primary_host: 'gate.example.test', in_scope_hosts: ['gate.example.test'], status: 'blocked', login_required: 1, login_gate_note: 'captcha', attempt_count: 1, max_attempts: 3, last_attempt_at: '2026-11-25T06:00:00Z', created_at: '2026-11-24T12:00:00Z', updated_at: '2026-11-25T06:00:00Z', areas_total: 2, areas_closed: 0, progress_pct: 0, pending_gate_id: 'gate-demo' },
  { id: 't-done', program_name: 'Done Program', platform: 'independent', asset_type: 'web', primary_host: 'done.example.test', in_scope_hosts: ['done.example.test'], status: 'completed', login_required: 0, login_gate_note: null, attempt_count: 1, max_attempts: 3, last_attempt_at: '2026-11-24T18:00:00Z', created_at: '2026-11-24T09:00:00Z', updated_at: '2026-11-24T18:00:00Z', areas_total: 3, areas_closed: 3, progress_pct: 100, pending_gate_id: null },
  { id: 't-quarantined', program_name: 'Bad Program', platform: 'internal', asset_type: 'web', primary_host: 'bad.example.test', in_scope_hosts: ['bad.example.test'], status: 'quarantined', login_required: 0, login_gate_note: null, attempt_count: 3, max_attempts: 3, last_attempt_at: '2026-11-24T15:00:00Z', created_at: '2026-11-24T08:00:00Z', updated_at: '2026-11-24T15:00:00Z', areas_total: 1, areas_closed: 0, progress_pct: 0, pending_gate_id: null, quarantine_reason: 'breaker: attempt 3/3' },
]

export const mockFindings = [
  { id: 'f-1111', target_id: 't-demo', area_id: 't-demo:demo.example.test', title: 'Reflected XSS on search endpoint', bug_class: 'xss', severity: 'high', status: 'valid', created_at: '2026-11-25T08:10:00Z', verified_at: '2026-11-25T08:11:00Z', poc_markdown: '## Reproduction\n\n1. Buka `/search?q=<script>alert(1)</script>`\n2. Payload termuat ulang di respons.\n\n```\nGET /search?q=%3Cscript%3Ealert(1)%3C/script%3E\n```', raw_request_response: 'GET /search?q=%3Cscript%3Ealert(1)%3C/script%3E HTTP/1.1\nHost: demo.example.test\n\nHTTP/1.1 200 OK\nContent-Type: text/html\n\n<html>...<script>alert(1)</script>...</html>', verification_proof: 'replay-200-identical' },
  { id: 'f-2222', target_id: 't-demo', area_id: null, title: 'No rate limit on login', bug_class: 'auth', severity: 'critical', status: 'submitted', created_at: '2026-11-25T08:05:00Z', verified_at: null, poc_markdown: '## Reproduction\n\n100 percobaan login dalam 1 menit tanpa throttle.', raw_request_response: null, verification_proof: null },
  { id: 'f-3333', target_id: 't-demo', area_id: null, title: 'Verbose banner disclosure', bug_class: 'infoleak', severity: 'low', status: 'draft', created_at: '2026-11-25T08:00:00Z', verified_at: null, poc_markdown: '## Reproduction\n\nBanner server membocorkan versi komponen.', raw_request_response: null, verification_proof: null },
  { id: 'f-4444', target_id: 't-blocked', area_id: null, title: 'IDOR on invoice endpoint', bug_class: 'idor', severity: 'medium', status: 'verifying', created_at: '2026-11-25T07:30:00Z', verified_at: null, poc_markdown: '## Reproduction\n\nGanti id invoice milik user lain.', raw_request_response: null, verification_proof: null },
  { id: 'f-5555', target_id: 't-done', area_id: null, title: 'CSRF pada update email', bug_class: 'csrf', severity: 'medium', status: 'invalid', created_at: '2026-11-25T07:00:00Z', verified_at: null, poc_markdown: '## Reproduction\n\nTidak ada anti-CSRF token.', raw_request_response: null, verification_proof: null },
]

export const mockApprovals = [
  { id: 'gate-demo-1', target_id: 't-blocked', gate_name: 'registration_captcha', required_action: 'manual_token_input', status: 'pending', context_data: { reason: 'Turnstile challenge on registration', token: 'supersecret-token-123' }, resolution_data: null, created_at: '2026-11-25T08:13:00Z', resolved_at: null },
  { id: 'gate-demo-2', target_id: 't-demo', gate_name: 'scope_expansion', required_action: 'approve_scope', status: 'pending', context_data: { requested_hosts: ['api.demo.example.test'], reason: 'Found in robots.txt' }, resolution_data: null, created_at: '2026-11-25T08:12:30Z', resolved_at: null },
]

export const mockProviders = [
  { id: 'prov-1', name: '9router-gateway', base_url: 'http://127.0.0.1:20128/v1', api_mode: 'chat_completions', enabled: true, created_at: '2026-11-24T09:00:00Z', updated_at: '2026-11-25T08:00:00Z' },
]

export const mockRoles = [
  { role: 'worker', provider_id: 'prov-1', model_id: 'kimi-k2.7-code', temperature: 0.2, max_steps: 60, updated_at: '2026-11-25T08:00:00Z', applies_to: 'next_runs' },
  { role: 'verifier', provider_id: null, model_id: null, temperature: null, max_steps: null, updated_at: null, applies_to: 'next_runs' },
  { role: 'judge', provider_id: null, model_id: null, temperature: null, max_steps: null, updated_at: null, applies_to: 'next_runs' },
  { role: 'triage', provider_id: null, model_id: null, temperature: null, max_steps: null, updated_at: null, applies_to: 'next_runs' },
]

export const mockMessages = [
  { run_id: 'run-7c9e', seq: 0, role: 'user', content: 'Audit target t-demo sesuai scope.', tool_calls: null, tool_call_id: null, created_at: '2026-11-25T08:12:01Z' },
  { run_id: 'run-7c9e', seq: 1, role: 'assistant', content: 'Mulai dengan discovery scope.', tool_calls: [{ id: 'call_1', type: 'function', function: { name: 'run_tool', arguments: '{"tool":"katana","args":["-u","https://demo.example.test"]}' } }], tool_call_id: null, created_at: '2026-11-25T08:12:05Z' },
  { run_id: 'run-7c9e', seq: 2, role: 'tool', content: 'https://demo.example.test [200] [title: Demo]', tool_calls: null, tool_call_id: 'call_1', created_at: '2026-11-25T08:12:09Z' },
]

export const mockTools = [
  { run_id: 'run-7c9e', seq: 1, tool_name: 'run_tool', args: { tool: 'katana', target_host: 'demo.example.test', args: ['-u', 'https://demo.example.test'] }, target_host: 'demo.example.test', in_scope: true, exit_code: 0, output_excerpt: 'https://demo.example.test [200] [title: Demo]', duration_ms: 1842, created_at: '2026-11-25T08:12:09Z' },
  { run_id: 'run-7c9e', seq: 2, tool_name: 'http_request', args: { target_host: 'outside.example.test' }, target_host: 'outside.example.test', in_scope: false, exit_code: null, output_excerpt: 'scope violation: host outside in_scope_hosts', duration_ms: 0, created_at: '2026-11-25T08:12:20Z' },
  { run_id: 'run-7c9e', seq: 3, tool_name: 'run_tool', args: { tool: 'httpx', target_host: 'demo.example.test', args: ['-u', 'https://demo.example.test'] }, target_host: 'demo.example.test', in_scope: true, exit_code: 0, output_excerpt: 'https://demo.example.test [200]', duration_ms: 980, created_at: '2026-11-25T08:12:31Z' },
]

export const mockModels = [
  { provider_id: 'prov-1', model_id: 'kimi-k2.7-code', context_length: 131072, fetched_at: '2026-11-25T08:00:00Z' },
  { provider_id: 'prov-1', model_id: 'gemini-3.8-flash-high', context_length: 1048576, fetched_at: '2026-11-25T08:00:00Z' },
]

export const mockEvents = [
  { id: 1, target_id: 't-demo', agent_id: 'worker', run_id: 'run-7c9e', event_type: 'task.started', severity: 'info', payload: { target_id: 't-demo' }, created_at: '2026-11-25T08:12:00Z' },
  { id: 2, target_id: 't-demo', agent_id: 'worker', run_id: 'run-7c9e', event_type: 'agent.step', severity: 'info', payload: { step: 4, tool_calls: 1 }, created_at: '2026-11-25T08:13:00Z' },
  { id: 3, target_id: 't-blocked', agent_id: 'worker', run_id: null, event_type: 'gate.blocked', severity: 'warn', payload: { gate_name: 'registration_captcha' }, created_at: '2026-11-25T08:13:10Z' },
]

export function mockResponse<T>(path: string, init: RequestInit): T {
  const method = (init.method || 'GET').toUpperCase()
  if (method !== 'GET') return { ok: true } as T
  if (path === '/healthz') return mockHealth as T
  if (path.startsWith('/api/runs/') && path.endsWith('/messages')) return { items: mockMessages, next_seq: 3 } as T
  if (path.startsWith('/api/runs/') && path.endsWith('/tools')) return { items: mockTools, total: mockTools.length } as T
  if (path === '/api/runs' || path.startsWith('/api/runs?')) return { items: mockRuns, total: mockRuns.length } as T
  if (path === '/api/targets' || path.startsWith('/api/targets?')) return { items: mockTargets, total: mockTargets.length } as T
  if (path === '/api/findings' || path.startsWith('/api/findings?')) return { items: mockFindings, total: mockFindings.length } as T
  if (path.startsWith('/api/findings/')) return mockFindings[0] as T
  if (path === '/api/gate/approvals' || path.startsWith('/api/gate/approvals?')) return { items: mockApprovals, total: mockApprovals.length } as T
  if (path === '/api/providers' || path.startsWith('/api/providers?')) return { items: mockProviders, total: mockProviders.length } as T
  if (path === '/api/settings/roles') return { items: mockRoles } as T
  if (path === '/api/models' || path.startsWith('/api/models?')) return { items: mockModels, total: mockModels.length } as T
  if (path === '/api/events' || path.startsWith('/api/events?')) return { items: mockEvents, last_id: 3 } as T
  if (path === '/api/usage') return { window: '1d', tokens_in: 12840, tokens_out: 5421, requests: 96, limit: null } as T
  if (path === '/api/control/switches') return { scheduler_status: 'active', kill_switch_active: 0, drain_mode: 0 } as T
  return { items: [], total: 0 } as T
}

export function mockEvent(id: number): any {
  const kinds = ['agent.step', 'tool.result', 'model.request', 'model.response']
  const kind = kinds[id % kinds.length]
  return {
    id, target_id: 't-demo', agent_id: 'worker', run_id: 'run-7c9e', event_type: kind,
    severity: id % 7 === 0 ? 'warn' : 'info',
    payload: kind === 'agent.step' ? { step: id, tool_calls: 1 } : kind === 'tool.result' ? { tool: 'httpx', exit_code: 0 } : { provider_id: 'prov-1', model_id: 'kimi-k2.7-code' },
    created_at: new Date(Date.now() + id * 1000).toISOString().replace(/\.\d+Z$/, 'Z'),
  }
}
