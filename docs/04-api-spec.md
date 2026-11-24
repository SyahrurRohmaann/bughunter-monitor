# 04 — API Specification (REST + WebSocket)

**Sistem:** Control plane pipeline audit keamanan otonom. **Dasar:** `[SPEC]` ADD-v1.1 8 (kontrak) + SPEC-A 4; koreksi port 8790 → 8791 `[DECISION D-08]`; endpoint resolve ditambahkan `[DECISION D-03]`; endpoint di luar daftar SPEC-A dicatat `[DECISION D-04]`. Model Pydantic hidup di `controlplane/api/schemas.py`; `openapi.yaml` diturunkan dari situ (ADD 8.3). **Bahasa:** prosa Indonesia, identifier Inggris.

---

## 1. Konvensi `[SPEC]` ADD 8.1

- Base path `/api`; JSON; UTF-8; waktu ISO-8601 UTC (`...Z`).
- **Error:** body `{ "error": { "code": string, "message": string, "details?: object } }`.
- Kode status: 400 validasi, 401 tidak terautentikasi, 403 peran tidak cukup, 404 tidak ada, 409 transisi state tidak valid atau duplikat, 422 body tidak lolos skema, 503 DB tidak tersedia.
- **Paginasi:** `limit` (default 50, maks 200) + `offset`; respons list `{ items: [...], total: number }`. Event pakai `since_id` (cursor).
- **Auth:** `Authorization: Bearer <token>`; token dibuat CLI `python -m controlplane.cli token create --name X --role R`, ditampilkan sekali, disimpan sha256. `/healthz` publik, informasi minimal tanpa token.
- **Audit:** aksi operator menulis event dengan `agent_id = operator:<nama token>`.
- **Jaringan:** bind `127.0.0.1` default; eksposur luar hanya reverse proxy TLS/VPN `[OPEN: OQ-5]`. CORS same-origin saja.

Matriks peran: **O**=operator, **W**=worker, **V**=verifier, **R**=viewer; semua peran dapat membaca kecuali dinyatakan lain; operator mencakup viewer.

## 2. Registry `event_type` (16) `[SPEC]` ADD 8.4 + `[DECISION D-13]`

`task.started`, `task.completed`, `worker.heartbeat`, `worker.timeout`, `worker.killed`, `tool.call`, `finding.created`, `finding.status_changed`, `gate.blocked`, `gate.resolved`, `circuit_breaker_tripped`, `scope.violation`, `switch.changed`, `target.status_changed`, `orchestrator.recovered`, `usage.reported`. Jenis baru wajib masuk registry sebelum dipakai.

## 3. Objek Utama `[SPEC]` ADD 8.3

- **Target:** semua kolom `targets` (`in_scope_hosts` array) + `areas_total`, `areas_closed`, `progress_pct`, `pending_gate_id` (nullable).
- **Area:** kolom `target_areas`, `bug_classes` array.
- **Event:** `{ id, target_id, agent_id, run_id, event_type, severity, payload (object), created_at }`.
- **Run:** kolom `worker_runs`.

Model Pydantic (nama kelas): `TargetIn`, `TargetUpdate`, `Target`, `AreaIn`, `AreaUpdate`, `Area`, `GateCheckOut`, `ApprovalIn`, `ApprovalResolveIn`, `Approval`, `FindingIngestIn`, `FindingStatusUpdate`, `Finding`, `FindingSummary`, `EventIn`, `Event`, `SwitchIn`, `SwitchState`, `Run`, `UsageOut`, `List`, `Error`. Semua enum pakai `Literal[...]` identik dengan CHECK DDL (`03-database-schema.md` §1).

## 4. Endpoint

| # | Method + Path | Peran | Request | Sukses | Status |
| --- | --- | --- | --- | --- | --- |
| 1 | GET `/healthz` | publik | - | `{ status, db, orchestrator: { state, pid, workers: [{ run_id, target_id, pid, pgid }] }, version }` | 200 |
| 2 | GET `/api/targets` | R+ | query `status`, `q`, `limit`, `offset` | `{ items: [Target], total }` | 200 |
| 3 | POST `/api/targets` | O | `TargetIn` | Target; 409 id sudah ada; 422 slug tidak cocok `^[a-z0-9][a-z0-9-]{1,62}$` | 201 |
| 4 | GET `/api/targets/{id}` | R+ | - | Target + `areas[]` | 200, 404 |
| 5 | PATCH `/api/targets/{id}` | O | `TargetUpdate` (`in_scope_hosts`, `max_attempts`, `login_gate_note`) | Target | 200, 404, 422 |
| 6 | POST `/api/targets/{id}/quarantine` | O | `{ reason }` wajib | Target (`quarantined`, `quarantine_reason`, `quarantined_at`) | 200, 404, 400 |
| 7 | POST `/api/targets/{id}/requeue` | O | `{ reset_attempts: bool }` | Target (`queued`; attempt reset bila true) | 200, 404 |
| 8 | GET `/api/targets/{id}/areas` | R+ | - | `{ items: [Area] }` | 200 |
| 9 | POST `/api/targets/{id}/areas` | W | `AreaIn` `{ id, scope, bug_classes[] }` | Area 201 (discovery) | 201, 404, 422 |
| 10 | PATCH `/api/areas/{id}` | W, O | `AreaUpdate` `{ status, blocker_reason?, verdict? }` | Area (validasi 6.2) | 200, 404, 409 |
| 11 | GET `/api/gate/check/{target_id}` | W | - | `{ decision: allow\|hold\|deny, reason_code, message, retry_after_seconds? }` **selalu 200** | 200 |
| 12 | GET `/api/gate/approvals` | R+ | query `status`, `target_id` | `{ items: [Approval], total }` | 200 |
| 13 | POST `/api/gate/approvals` | W | `ApprovalIn` `{ target_id, gate_name, required_action, context_data? }` | Approval; target → `blocked`; 409 bila pending duplikat | 201, 409 |
| 14 | POST `/api/gate/approvals/{id}/resolve` | O | `ApprovalResolveIn` `{ decision: approved\|rejected, resolution_data? }` | Approval; transisi target 6.1 | 200, 404, 409 |
| 15 | GET `/api/findings` | R+ | query `target_id`, `bug_class`, `severity`, `status`, `limit`, `offset` | `{ items: [FindingSummary], total }` | 200 |
| 16 | GET `/api/findings/{id}` | R+ | - | Finding penuh (PoC, raw request/response, proof) | 200, 404 |
| 17 | POST `/api/findings/ingest` | W | `FindingIngestIn` `{ target_id, area_id?, title, bug_class, severity, poc_markdown, raw_request_response? }` | Finding `status=draft`; redaksi rahasia otomatis | 201, 422 |
| 18 | PATCH `/api/findings/{id}/status` | V, O | `FindingStatusUpdate` `{ status, verification_proof? }` | Finding (invarian 6.3) | 200, 403, 404, 409, 422 |
| 19 | POST `/api/telemetry/event` | W, V | `EventIn` `{ target_id?, agent_id, run_id?, event_type, severity?, payload }` | `{ id }` | 201, 422 |
| 20 | GET `/api/events` | R+ | query `target_id`, `event_type`, `severity`, `since_id`, `limit` | `{ items: [Event], last_id }` | 200 |
| 21 | GET `/api/control/switches` | R+ | - | `SwitchState` `{ scheduler_status, kill_switch_active, drain_mode }` | 200 |
| 22 | POST `/api/control/switch` | O | `SwitchIn` `{ key, value, confirm: true }` | SwitchState; 400 bila `confirm` tidak true untuk kill switch | 200, 400 |
| 23 | GET `/api/runs` | R+ | query `status`, `target_id` | `{ items: [Run], total }` | 200 |
| 24 | POST `/api/runs/{id}/stop` | O | - | Run (`killed`) | 200, 404 |
| 25 | GET `/api/usage` | R+ | - | `{ window, tokens_in, tokens_out, requests, limit? }` `[OPEN: OQ-3]` | 200 |

Nilai valid switch `[SPEC]` ADD 8.2: `scheduler_status` ∈ active/paused; `kill_switch_active` ∈ 0/1; `drain_mode` ∈ 0/1. `confirm` wajib true untuk kill switch.

## 5. Contoh

POST `/api/targets` (request):

```json
{ "id": "todoist", "program_name": "Todoist", "platform": "hackerone",
  "asset_type": "web", "primary_host": "app.todoist.com",
  "in_scope_hosts": ["*.todoist.com"], "login_required": true,
  "login_gate_note": "session cookie via secret_ref", "max_attempts": 3 }
```

POST `/api/targets` (respons 201):

```json
{ "id": "todoist", "program_name": "Todoist", "platform": "hackerone",
  "asset_type": "web", "primary_host": "app.todoist.com",
  "in_scope_hosts": ["*.todoist.com"], "status": "queued",
  "login_required": true, "login_gate_note": "session cookie via secret_ref",
  "attempt_count": 0, "max_attempts": 3, "last_attempt_at": null,
  "quarantine_reason": null, "quarantined_at": null,
  "created_at": "2026-11-24T10:00:00Z", "updated_at": "2026-11-24T10:00:00Z",
  "areas_total": 0, "areas_closed": 0, "progress_pct": 0, "pending_gate_id": null }
```

GET `/api/gate/check/todoist` (respons 200):

```json
{ "decision": "hold", "reason_code": "scheduler_paused",
  "message": "scheduler paused; heartbeat tetap dikirim", "retry_after_seconds": 30 }
```

POST `/api/gate/approvals` (request):

```json
{ "target_id": "todoist", "gate_name": "registration_captcha",
  "required_action": "manual_token_input",
  "context_data": { "secret_ref": "file:///opt/data/secrets/todoist_captcha.txt", "hint": "bypass Turnstile" } }
```

POST `/api/gate/approvals/{id}/resolve` (request):

```json
{ "decision": "approved", "resolution_data": { "note": "captcha teratasi, token via secret_ref" } }
```

PATCH `/api/findings/{id}/status` (request, role verifier):

```json
{ "status": "valid", "verification_proof": "replay 200 + body diff attached" }
```

GET `/api/events?since_id=100&limit=10` (respons 200):

```json
{ "items": [ { "id": 101, "target_id": "todoist", "agent_id": "worker1",
    "run_id": "7c9e...", "event_type": "tool.call", "severity": "info",
    "payload": { "tool": "httpx", "host": "app.todoist.com" },
    "created_at": "2026-11-24T10:01:00Z" } ], "last_id": 101 }
```

POST `/api/telemetry/event` (request):

```json
{ "target_id": "todoist", "agent_id": "worker1", "run_id": "7c9e...",
  "event_type": "worker.heartbeat", "severity": "info", "payload": { "slot": 1 } }
```

POST `/api/control/switch` (request):

```json
{ "key": "kill_switch_active", "value": 1, "confirm": true }
```

GET `/healthz` (respons 200 tanpa token):

```json
{ "status": "ok", "db": "ok",
  "orchestrator": { "state": "active", "pid": 4242, "workers": [] }, "version": "0.1.0" }
```

Error (respons 409):

```json
{ "error": { "code": "illegal_transition",
  "message": "targets: completed -> queued tanpa rescan manual",
  "details": { "from": "completed", "to": "queued" } } }
```

## 6. WebSocket `/ws` `[SPEC]` ADD 9

- Auth: token lewat query `?token=` atau pesan pertama `{ "type": "auth", "token": "..." }`; tanpa auth valid dalam 5 dtk → tutup kode 4401.
- Server → client: `hello { last_event_id }`; `event { data: Event }`; `state { entity: target|gate|finding|switch, data }`; `ping` tiap 20 dtk.
- Client → server: `subscribe { filters: { target_id?, severity_min? } }`; `resume { since_id }` (backlog maks 500; sisanya REST `/api/events`); `pong`.
- Broadcast: API tail `pipeline_events` (`id > last_id` tiap 500 ms) `[DECISION]` ADD 9; DB SSOT, tanpa broker.
- Backpressure: antrean per klien maks 1000 pesan; klien lambat diputus.

## 7. Invarian yang Diuji di Level API

1. Transisi state ilegal → 409 + event `warn` (state machine terpusat; aturan keras #3).
2. Satu gate pending per `(target_id, gate_name)` → 409 (indeks `uq_gate_pending`).
3. `findings.status=valid` tanpa `verification_proof` + `raw_request_response` → 409 (DB CHECK; aturan keras #4).
4. `targets.status=quarantined` tanpa `reason` → 400/422 (DB CHECK).
5. Role kurang → 403; token tidak ada/kedaluwarsa → 401; token dicabut → 401.
6. `gate/check` selalu 200 meski `deny` (worker tidak perlu menangani error HTTP untuk keputusan gate).
