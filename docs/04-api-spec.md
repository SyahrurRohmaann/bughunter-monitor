# 04 — API Specification (REST + WebSocket, Agent Runtime)

**Sistem:** Control plane pipeline audit keamanan otonom. **Dasar:** `[SPEC]` ADD-v1.1 8 + SPEC-A 4, dengan pivot agent runtime `[DECISION F-18]` (provider/model CRUD, transkrip agent, riwayat tool). Port API 8791 `[DECISION D-08]`. Model Pydantic hidup di `controlplane/api/schemas.py`; `openapi.yaml` diturunkan dari situ (ADD 8.3). **Bahasa:** prosa Indonesia, identifier Inggris.

---

## 1. Konvensi `[SPEC]` ADD 8.1

- Base path `/api`; JSON; UTF-8; waktu ISO-8601 UTC (`...Z`).
- **Error:** body `{ "error": { "code": string, "message": string, "details?: object } }`.
- Kode status: 400 validasi, 401 tidak terautentikasi, 403 peran tidak cukup, 404 tidak ada, 409 transisi state tidak valid atau duplikat (termasuk provider yang masih dipakai), 422 body tidak lolos skema, 502 provider LLM tidak bisa dihubungi (endpoint `test`), 503 DB tidak tersedia.
- **Paginasi:** `limit` (default 50, maks 200) + `offset`; respons list `{ items: [...], total: number }`. Event pakai `since_id` (cursor). Transkrip agent pakai `after_seq` (cursor).
- **Auth:** `Authorization: Bearer <token>`; token dibuat CLI `python -m controlplane.cli token create --name X --role R`, ditampilkan sekali, disimpan sha256. `/healthz` publik, informasi minimal tanpa token.
- **Audit:** aksi operator menulis event dengan `agent_id = operator:<nama token>`.
- **Rahasia:** tidak ada endpoint yang **mengembalikan** API key — baik sebagian, hash, maupun panjangnya. Key hanya diterima (write-only) dan disimpan ke file `0600` (`api_key_ref`) (aturan keras #6).
- **Jaringan:** bind `127.0.0.1` default; eksposur luar hanya reverse proxy TLS/VPN `[OPEN: OQ-5]`. CORS same-origin saja.

Matriks peran: **O**=operator, **W**=worker/agent, **V**=verifier, **R**=viewer; semua peran dapat membaca kecuali dinyatakan lain; operator mencakup viewer.

## 2. Registry `event_type`

Registry adalah satu-satunya sumber jenis event yang sah (`controlplane/db/registry.py`). Jenis baru wajib masuk registry sebelum dipakai; menambah jenis = satu baris di `EVENT_TYPES` (pekerjaan kode N1, bukan dokumen ini).

**Registry lama (16)** `[SPEC]` ADD 8.4 + D-13: `task.started`, `task.completed`, `worker.heartbeat`, `worker.timeout`, `worker.killed`, `tool.call`, `finding.created`, `finding.status_changed`, `gate.blocked`, `gate.resolved`, `circuit_breaker_tripped`, `scope.violation`, `switch.changed`, `target.status_changed`, `orchestrator.recovered`, `usage.reported`.

**Registry agent runtime (6 baru, `[DECISION F-19]`)**: `agent.step`, `model.request`, `model.response`, `tool.result`, `provider.changed`, `settings.changed`.

| Event | Kapan | `payload` (contoh kunci) |
| --- | --- | --- |
| `agent.step` | satu iterasi loop selesai | `{step, tool_calls: n, tokens_in?, tokens_out?}` |
| `model.request` | sebelum `POST /chat/completions` | `{provider_id, model_id, messages: n, tools: n, mode}` |
| `model.response` | respons diterima / gagal | `{status, latency_ms, tool_calls: n, finish_reason?, error_code?}` |
| `tool.result` | setelah tool dieksekusi | `{tool, target_host?, exit_code?, duration_ms, truncated}` |
| `provider.changed` | create/update/delete/test provider | `{provider_id, action}` |
| `settings.changed` | PATCH `role_settings` | `{role, provider_id, model_id, max_steps, temperature}` |

Larangan: payload event **tidak boleh** memuat API key, header `Authorization`, isi file rahasia, atau body mentah yang belum diredaksi.

## 3. Objek Utama `[SPEC]` ADD 8.3

- **Target:** semua kolom `targets` (`in_scope_hosts` array) + `areas_total`, `areas_closed`, `progress_pct`, `pending_gate_id`.
- **Area:** kolom `target_areas`, `bug_classes` array.
- **Event:** `{ id, target_id, agent_id, run_id, event_type, severity, payload, created_at }`.
- **Run:** kolom `worker_runs` termasuk `provider_id`, `model_id`, `agent_config` (snapshot; tanpa rahasia).
- **Provider:** `{ id, name, base_url, api_mode, enabled, created_at, updated_at }` — **tanpa** `api_key`/`api_key_ref`.
- **Model:** `{ provider_id, model_id, context_length, fetched_at }`.
- **RoleSetting:** `{ role, provider_id, model_id, temperature, max_steps, updated_at }`.
- **AgentMessage:** `{ run_id, seq, role, content, tool_calls?, tool_call_id?, created_at }`.
- **ToolInvocation:** `{ run_id, seq, tool_name, args, target_host, in_scope, exit_code, output_excerpt, duration_ms, created_at }`; `in_scope` bernilai `true`/`false` untuk tool ber-scope dan `null` untuk tool non-jaringan.

Model Pydantic (nama kelas): `TargetIn`, `TargetUpdate`, `Target`, `AreaIn`, `AreaUpdate`, `Area`, `GateCheckOut`, `ApprovalIn`, `ApprovalResolveIn`, `Approval`, `FindingIngestIn`, `FindingStatusUpdate`, `Finding`, `FindingSummary`, `EventIn`, `Event`, `SwitchIn`, `SwitchState`, `Run`, `UsageOut`, `ProviderIn`, `ProviderUpdate`, `Provider`, `ModelEntry`, `RoleSettingIn`, `RoleSetting`, `AgentMessage`, `ToolInvocation`, `List`, `Error`. Semua enum pakai `Literal[...]` identik dengan CHECK DDL (`03-database-schema.md`).

## 4. Endpoint lama (dipertahankan, kontrak tidak berubah)

| # | Method + Path | Peran | Request | Sukses | Status |
| --- | --- | --- | --- | --- | --- |
| 1 | GET `/healthz` | publik | - | `{ status, db, orchestrator: { state, pid, workers: [{ run_id, target_id, pid, pgid }] }, version }` | 200 |
| 2 | GET `/api/targets` | R+ | query `status`, `q`, `limit`, `offset` | `{ items: [Target], total }` | 200 |
| 3 | POST `/api/targets` | O | `TargetIn` | Target; 409 id sudah ada; 422 slug tidak cocok | 201 |
| 4 | GET `/api/targets/{id}` | R+ | - | Target + `areas[]` | 200, 404 |
| 5 | PATCH `/api/targets/{id}` | O | `TargetUpdate` | Target | 200, 404, 422 |
| 6 | POST `/api/targets/{id}/quarantine` | O | `{ reason }` wajib | Target | 200, 404, 400 |
| 7 | POST `/api/targets/{id}/requeue` | O | `{ reset_attempts: bool }` | Target | 200, 404 |
| 8 | GET `/api/targets/{id}/areas` | R+ | - | `{ items: [Area] }` | 200 |
| 9 | POST `/api/targets/{id}/areas` | W | `AreaIn` `{ id, scope, bug_classes[] }` | Area | 201, 404, 422 |
| 10 | PATCH `/api/areas/{id}` | W, O | `AreaUpdate` `{ status, blocker_reason?, verdict? }` | Area | 200, 404, 409 |
| 11 | GET `/api/gate/check/{target_id}` | W | - | `{ decision: allow\|hold\|deny, reason_code, message, retry_after_seconds? }` **selalu 200** | 200 |
| 12 | GET `/api/gate/approvals` | R+ | query `status`, `target_id` | `{ items: [Approval], total }` | 200 |
| 13 | POST `/api/gate/approvals` | W | `ApprovalIn` | Approval; target → `blocked`; 409 pending duplikat | 201, 409 |
| 14 | POST `/api/gate/approvals/{id}/resolve` | O | `ApprovalResolveIn` | Approval | 200, 404, 409 |
| 15 | GET `/api/findings` | R+ | query `target_id`, `bug_class`, `severity`, `status`, `limit`, `offset` | `{ items: [FindingSummary], total }` | 200 |
| 16 | GET `/api/findings/{id}` | R+ | - | Finding penuh | 200, 404 |
| 17 | POST `/api/findings/ingest` | W | `FindingIngestIn` | Finding `draft`; redaksi otomatis | 201, 422 |
| 18 | PATCH `/api/findings/{id}/status` | V, O | `FindingStatusUpdate` | Finding | 200, 403, 404, 409, 422 |
| 19 | POST `/api/telemetry/event` | W, V | `EventIn` | `{ id }` | 201, 422 |
| 20 | GET `/api/events` | R+ | query `target_id`, `event_type`, `severity`, `since_id`, `limit` | `{ items: [Event], last_id }` | 200 |
| 21 | GET `/api/control/switches` | R+ | - | `{ scheduler_status, kill_switch_active, drain_mode }` | 200 |
| 22 | POST `/api/control/switch` | O | `SwitchIn` `{ key, value, confirm: true }` | SwitchState | 200, 400 |
| 23 | GET `/api/runs` | R+ | query `status`, `target_id` | `{ items: [Run], total }` | 200 |
| 24 | POST `/api/runs/{id}/stop` | O | - | Run (`killed`) | 200, 404 |
| 25 | GET `/api/usage` | R+ | - | `{ window, tokens_in, tokens_out, requests, limit? }` `[OPEN: OQ-3]` | 200 |

Nilai valid switch `[SPEC]` ADD 8.2: `scheduler_status` ∈ active/paused; `kill_switch_active` ∈ 0/1; `drain_mode` ∈ 0/1. `confirm` wajib true untuk kill switch.

Catatan `#24`: `stop` **wajib** mencatat `end_reason='operator_stop'`, memicu `os.killpg(pgid, SIGTERM)` (bila `pgid > 0`; `pgid <= 0` ditolak `invalid-pgid`, F-17c), lalu `SIGKILL` setelah `CP_KILL_GRACE_S`. Endpoint ini tidak boleh sekadar menulis status DB.

## 5. Endpoint baru — provider, model, peran, transkrip

| # | Method + Path | Peran | Request | Sukses | Status |
| --- | --- | --- | --- | --- | --- |
| 26 | GET `/api/providers` | R+ | query `enabled?` | `{ items: [Provider], total }` — **tanpa** key/ref | 200 |
| 27 | POST `/api/providers` | O | `{ name, base_url, api_key, api_mode? }` | Provider (tanpa key); key ditulis ke file `0600`, `api_key_ref` disimpan | 201, 409 nama duplikat, 422 |
| 28 | PATCH `/api/providers/{id}` | O | `{ name?, base_url?, api_key?, api_mode?, enabled? }` | Provider; bila `api_key` ada → file ditulis ulang (atomik, `0600`) | 200, 404, 422 |
| 29 | DELETE `/api/providers/{id}` | O | - | 204; **409** bila provider dipakai `role_settings` | 204, 404, 409 |
| 30 | POST `/api/providers/{id}/test` | O | - | `{ ok, latency_ms, models: [ModelEntry], tested_at }`; mengisi `model_catalog` | 200, 404, 502 |
| 31 | GET `/api/models` | R+ | query `provider_id?`, `q?` | `{ items: [ModelEntry], total }` dari cache | 200 |
| 32 | GET `/api/settings/roles` | R+ | - | `{ items: [RoleSetting] }` (role yang belum diset tampil `provider_id: null`) | 200 |
| 33 | PATCH `/api/settings/roles/{role}` | O | `{ provider_id, model_id, temperature?, max_steps? }` | RoleSetting; 422 bila role tidak valid atau `model_id` tidak ada di `model_catalog` provider itu | 200, 404, 422 |
| 34 | GET `/api/runs/{id}/messages` | R+ | query `after_seq?`, `limit` | `{ items: [AgentMessage], next_seq }` | 200, 404 |
| 35 | GET `/api/runs/{id}/tools` | R+ | query `limit`, `offset` | `{ items: [ToolInvocation], total }` | 200, 404 |
| 36 | POST `/api/auth/login` | publik | `{ username, password }` | `{ token, name, role }` — token tampil sekali | 200; 401 `invalid_credentials`, 422, 429 `too_many_attempts` |
| 37 | POST `/api/auth/password` | O | `{ old_password, new_password }` | `{ ok }` — token aktif TIDAK dicabut | 200; 403 `wrong_old_password`, 422 `weak_password` |
| 38 | GET `/api/auth/me` | R+ | - | `{ name, role }` dari token | 200, 401 |
| 39 | GET `/api/discovery/prompts` | R+ | - | `{ items: [{category, template(≤300 char), is_universal}], categories }` | 200 |
| 40 | POST `/api/discovery/prompts` | O | `{ category, template }` | `{ category, updated }` — upsert blok kategori | 200; 422 `category_required`/`template_empty`/`unknown_placeholder` |
| 41 | PATCH `/api/findings/{id}/status` | V+/O | `{ status, verification_proof?, category? }` | Finding (full) — status siklus hidup (draft/verifying/valid/invalid/submitted/accepted/duplicate/out_of_scope) + kategori (valid/invalid/staging) | 200; 403 role; 409 `illegal_transition`/`no_change`/`missing_proof` |

Detail perilaku:

- **#27/#28 (penulisan key)**: API menulis aturan keras #6 — file `CP_SECRETS_DIR/provider-<id>.key`, `chmod 0600`, `umask 077`, tulis atomik (tmp + `os.replace`). Bila penulisan gagal → transaksi DB dibatalkan (tidak ada provider tanpa `api_key_ref` yang sah). Respons **tidak** memuat potongan key.
- **#29 (DELETE)**: `role_settings.provider_id` memakai `ON DELETE RESTRICT` (`03` §2) → API memetakan FK violation ke 409 `provider_in_use` beserta daftar role yang memakainya di `details`.
- **#30 (test)**: melakukan `GET {base_url}/models` dengan key dari file; sukses → upsert `model_catalog`, event `provider.changed {action:"tested"}`. Gagal koneksi/timeout → **502** `provider_unreachable`; respons 401 dari provider → **502** `provider_unauthorized` (jangan sampai key tercatat di pesan error).
- **#33 (roles)**: perubahan berlaku untuk run **berikutnya**; run aktif memakai snapshot `worker_runs` (`02` §3.3). Respons menyertakan `applies_to: "next_runs"`.
- **#34/#35 (kontrol penuh)**: transkrip agent dan riwayat tool adalah sumber data panel "agent steps" di SPA. `output_excerpt` sudah dipotong + diredaksi. `tool_invocations` dengan `in_scope=0` selalu `exit_code=null` (bukti tool tidak dijalankan).
- **#36–#38 (auth password, N18, F-38)**: login memverifikasi `operator_users` (pbkdf2, aturan keras #6 — plaintext tidak pernah masuk DB/log). 401 memakai pesan seragam `invalid_credentials` (tidak membocorkan username vs password). Rate-limit: ≥5 gagal per username dalam 15 menit → 429 `too_many_attempts` + event `warn`; login sukses menghapus counter. Ganti password wajib password lama dan tidak mencabut token sesi lain. Login publik di middleware (F-16): hanya `/api/auth/login` yang dikecualikan.
- **#39/#40 (prompt discovery, N17, F-39)**: template disimpan di `discovery_prompts` (bukan file flat). Placeholder dikenal: `{platform}`, `{category}`, `{hints}` — placeholder lain → 422 `unknown_placeholder` sebelum tersimpan (guard D-18). Blok kategori dipilih operator di wizard discovery (`POST /api/targets/discover` menerima `category` opsional).
- **#24 stop** sudah ada; **#26–#40** baru.
- **#41 (kategori vs status, N20)**: `category` (valid/invalid/staging) terpisah dari `status` (siklus laporan). `GET /api/findings` menerima filter `category`. Transisi status lewat state machine; `accepted`/`duplicate`/`out_of_scope` dan reopen hanya operator.

## 6. Contoh

POST `/api/targets` (request):

```json
{ "id": "todoist", "program_name": "Todoist", "platform": "hackerone",
  "asset_type": "web", "primary_host": "app.todoist.com",
  "in_scope_hosts": ["*.todoist.com"], "login_required": true,
  "login_gate_note": "session cookie via secret_ref", "max_attempts": 3 }
```

POST `/api/providers` (request — key dikirim sekali, tidak pernah dikembalikan):

```json
{ "name": "9router-vps", "base_url": "http://127.0.0.1:20128/v1",
  "api_key": "<key-dikirim-sekali-tidak-disimpan-di-repo/dokumen>",
  "api_mode": "chat_completions" }
```

POST `/api/providers` (respons 201 — perhatikan tidak ada key maupun `api_key_ref`):

```json
{ "id": "e2b1c1f0-8f0c-4b1c-9f4a-2d9d0f7c1a11", "name": "9router-vps",
  "base_url": "http://127.0.0.1:20128/v1", "api_mode": "chat_completions",
  "enabled": true, "created_at": "2026-11-25T09:00:00Z", "updated_at": "2026-11-25T09:00:00Z" }
```

POST `/api/providers/{id}/test` (respons 200):

```json
{ "ok": true, "latency_ms": 184, "tested_at": "2026-11-25T09:01:00Z",
  "models": [ { "provider_id": "e2b1c1f0-...", "model_id": "boz/qwen-4-max",
                "context_length": 131072, "fetched_at": "2026-11-25T09:01:00Z" } ] }
```

DELETE `/api/providers/{id}` saat masih dipakai (respons 409):

```json
{ "error": { "code": "provider_in_use",
  "message": "provider masih dipakai role_settings",
  "details": { "roles": ["worker", "verifier"] } } }
```

PATCH `/api/settings/roles/worker` (request):

```json
{ "provider_id": "e2b1c1f0-8f0c-4b1c-9f4a-2d9d0f7c1a11", "model_id": "boz/qwen-4-max",
  "temperature": 0.2, "max_steps": 60 }
```

PATCH `/api/settings/roles/worker` (respons 200):

```json
{ "role": "worker", "provider_id": "e2b1c1f0-...", "model_id": "boz/qwen-4-max",
  "temperature": 0.2, "max_steps": 60, "updated_at": "2026-11-25T09:02:00Z",
  "applies_to": "next_runs" }
```

GET `/api/runs/{id}/messages?after_seq=7&limit=2` (respons 200):

```json
{ "items": [
    { "run_id": "7c9e...", "seq": 8, "role": "assistant", "content": null,
      "tool_calls": [ { "id": "call_1", "type": "function",
        "function": { "name": "run_tool",
          "arguments": "{\"tool\":\"httpx\",\"target_host\":\"app.todoist.com\",\"args\":[\"-u\",\"https://app.todoist.com\"]}" } } ],
      "tool_call_id": null, "created_at": "2026-11-25T09:03:00Z" },
    { "run_id": "7c9e...", "seq": 9, "role": "tool", "content": "https://app.todoist.com [200] ...",
      "tool_calls": null, "tool_call_id": "call_1", "created_at": "2026-11-25T09:03:02Z" } ],
  "next_seq": 10 }
```

GET `/api/runs/{id}/tools` (respons 200):

```json
{ "items": [ { "run_id": "7c9e...", "seq": 3, "tool_name": "run_tool",
    "args": { "tool": "httpx", "target_host": "app.todoist.com", "args": ["-u", "https://app.todoist.com"] },
    "target_host": "app.todoist.com", "in_scope": true, "exit_code": 0,    "output_excerpt": "https://app.todoist.com [200] [title: Todoist]",
    "duration_ms": 1842, "created_at": "2026-11-25T09:03:02Z" } ], "total": 1 }
```

GET `/api/gate/check/todoist` (respons 200):

```json
{ "decision": "hold", "reason_code": "scheduler_paused",
  "message": "scheduler paused; heartbeat tetap dikirim", "retry_after_seconds": 30 }
```

POST `/api/telemetry/event` (request — event baru `agent.step`):

```json
{ "target_id": "todoist", "agent_id": "worker", "run_id": "7c9e...",
  "event_type": "agent.step", "severity": "info", "payload": { "step": 4, "tool_calls": 1 } }
```

Error transisi (respons 409):

```json
{ "error": { "code": "illegal_transition",
  "message": "targets: completed -> queued tanpa rescan manual",
  "details": { "from": "completed", "to": "queued" } } }
```

## 7. WebSocket `/ws` `[SPEC]` ADD 9

- Auth: token lewat query `?token=` atau pesan pertama `{ "type": "auth", "token": "..." }`; tanpa auth valid 5 dtk → tutup kode 4401.
- Server → client: `hello { last_event_id }`; `event { data: Event }`; `state { entity: target|gate|finding|switch|run, data }`; `ping` tiap 20 dtk.
- Client → server: `subscribe { filters: { target_id?, severity_min? } }`; `resume { since_id }` (backlog maks 500; sisanya REST `/api/events`); `pong`.
- Broadcast: API tail `pipeline_events` (`id > last_id` tiap 500 ms) `[DECISION]` ADD 9; DB SSOT, tanpa broker.
- Backpressure: antrean per klien maks 1000 pesan; klien lambat diputus.
- `state { entity: "run" }` membawa `{ run_id, status, step, last_tool }` dari event `agent.step`/`tool.result` agar panel kontrol worker hidup tanpa polling. Transkrip penuh tetap lewat `GET /api/runs/{id}/messages`.

## 8. Aturan Keras yang Terlihat di API

1. Tanpa state di file flat — semua status dibaca/ditulis DB.
2. Spawn/kill process group tidak diekspos sebagai endpoint bebas; hanya `runs/{id}/stop` dan kill switch yang memicu `os.killpg`.
3. Transisi state hanya lewat API → `transitions.py`; ilegal → 409.
4. `valid` wajib `verification_proof` + `raw_request_response` → 409 bila tidak.
5. Scope: agent tidak bisa memakai endpoint untuk mengeksekusi tool di luar scope — `run_tool`/`http_request` divalidasi sebelum eksekusi; pelanggaran exit 20.
6. Tidak ada endpoint yang mengembalikan API key/`api_key_ref`; key write-only (`ProviderIn.api_key`, OpenAPI `writeOnly: true`).
7. Skema hanya berubah lewat migrasi; API tidak menyediakan DDL.
8. `pipeline_events` append-only; `agent_messages`/`tool_invocations` tanpa endpoint update/hapus.

## 9. Invarian yang Diuji di Level API

1. Transisi state ilegal → 409 + event `warn` (aturan keras #3).
2. Satu gate pending per `(target_id, gate_name)` → 409.
3. `findings.status=valid` tanpa `verification_proof` + `raw_request_response` → 409 (aturan keras #4).
4. `targets.status=quarantined` tanpa `reason` → 400/422.
5. Role kurang → 403; token tidak ada/kedaluwarsa/dicabut → 401.
6. `gate/check` selalu 200 meski `deny`.
7. **Tidak ada endpoint yang mengembalikan API key** — test menyapu semua respons provider dan memastikan tidak ada field yang memuat key/ref (aturan keras #6).
8. `DELETE /api/providers/{id}` dipakai role → 409 `provider_in_use`.
9. `POST /api/providers/{id}/test` gagal koneksi → 502, **tanpa** key di body error maupun log.
10. `PATCH /api/settings/roles/{role}` tidak mengubah run berjalan; `worker_runs.agent_config` run lama tetap.
11. `tool_invocations` dengan `in_scope=0` selalu `exit_code=null`; `run_tool`/`http_request` selalu punya `target_host`.
12. `POST /api/runs/{id}/stop` memanggil killpg (diuji lewat probe) dan mencatat `end_reason='operator_stop'`.
