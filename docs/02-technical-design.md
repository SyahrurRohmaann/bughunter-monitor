# 02 — Technical Design

**Sistem:** Control plane pipeline audit keamanan otonom. **Pendamping:** SPEC-A, ADD-v1.1, `00-decision-log.md`, `03-database-schema.md`, `04-api-spec.md`. **Bahasa:** prosa Indonesia, identifier Inggris. Tag: `[SPEC]` = SPEC-A/ADD-v1.1, `[DECISION]` = decision log, `[ASSUMPTION]` = default yang bisa diubah, `[OPEN]` = tercatat di `00-open-questions.md`.

---

## 1. Prinsip Arsitektur

- **SSOT**: satu SQLite WAL `control.db` (`CP_DB_PATH`, default `/opt/data/control/control.db`). Tidak ada status di file flat, tidak ada penulis kedua (`kanban.db` Hermes tidak ditulis CP) `[DECISION D-16]`.
- **Dua proses terpisah**: `controlplane-api` (FastAPI, ASGI, `127.0.0.1:8791`) + `controlplane-orchestrator` (daemon Python), berbagi DB `[SPEC]` ADD 4, port dikoreksi dari 8790 (monitor-hub produksi sudah pakai) `[DECISION D-08]`.
- **Akses DB**: `sqlite3` stdlib (atau `aiosqlite` bila butuh async), SQL manual tanpa ORM berat `[ASSUMPTION]` ADD 4.
- **Konkurensi SQLite** `[SPEC]` ADD 4: transaksi pendek; `BEGIN IMMEDIATE` untuk write multi-statement; `busy_timeout=5000`; tidak ada transaksi terbuka melewati `await` atau panggilan jaringan.
- **Waktu**: UTC, ISO-8601 akhiran `Z` `[DECISION]` ADD 4. **ID**: UUID v4 (findings, approvals, runs); slug targets `[DECISION]` ADD 4.
- **Spawn**: `subprocess.Popen(..., start_new_session=True)`; mati lewat `os.killpg(pgid, ...)` `[DECISION D-01]`.
- **Frontend**: SPA React/Vite disajikan dari `/` `[DECISION D-07]`.

## 2. Diagram Komponen

```mermaid
flowchart LR
  OP[operator / reviewer / viewer browser] -->|HTTPS via reverse proxy TLS| SPA[SPA React/Vite dari /]
  SPA -->|REST + WS /ws| API[controlplane-api FastAPI 127.0.0.1:8791]
  API --> DB[(control.db SQLite WAL)]
  ORC[controlplane-orchestrator daemon] -->|claim atomik, state machine, breaker| DB
  ORC -->|spawn start_new_session=True, env CP_*| WK[worker Hermes CLI role=worker]
  ORC -->|spawn saat finding verifying| VF[verifier role=verifier profil ahmed]
  WK -->|REST + heartbeat 60s + usage-file| API
  VF -->|REST + verification_proof| API
  WK -->|toolchain nuclei katana httpx naabu bbot| SW[scope wrapper validator glob]
  SW -->|host di luar in_scope_hosts ditolak exit 20| DB2[(tidak ada trafik keluar)]
  WK -->|secret_ref file 0600| SEC[file rahasia di luar DB]
  API -->|tail pipeline_events tiap 500ms| WS[WS broadcast /ws]
  CLI[controlplane.cli token migrate backup prune] --> DB
```

## 3. Sequence

### 3.1 Claim target (per tick, 5 dtk) `[SPEC]` ADD 7.1

```mermaid
sequenceDiagram
  participant O as orchestrator
  participant DB as control.db
  participant W as worker process group
  O->>O: baca switches; deteksi timeout/exit; breaker
  alt scheduler_status=active AND drain_mode=0 AND kill_switch_active=0 AND slot<MAX_WORKERS
    O->>DB: BEGIN IMMEDIATE; UPDATE targets SET status='active' WHERE id=(SELECT queued ORDER BY COALESCE(last_attempt_at,'1970-01-01') ASC, created_at ASC LIMIT 1) RETURNING *; COMMIT
    DB-->>O: 1 row atau kosong
    O->>DB: INSERT worker_runs(pid,pgid,role,fingerprint)
    O->>W: Popen(start_new_session=True, env CP_*)
    O->>DB: event task.started
  end
```

### 3.2 Siklus worker

```mermaid
sequenceDiagram
  participant W as worker
  participant A as api
  participant DB as control.db
  participant S as scope wrapper
  W->>A: GET /api/gate/check/{target_id} (allow/hold/deny)
  W->>A: POST /api/targets/{id}/areas (discovery)
  W->>S: jalankan toolchain
  S-->>W: host di scope = jalan; di luar = tolak + exit 20
  W->>A: POST /api/telemetry/event (heartbeat 60s, tool.call)
  W->>A: POST /api/findings/ingest (status draft)
  W->>A: PATCH /api/findings/{id}/status (verifier/operator)
  W->>A: butuh intervensi? POST /api/gate/approvals lalu exit 10
  W-->>O: exit code 0/10/20/30/lain
  O->>DB: transisi state machine + event (satu transaksi)
```

### 3.3 Gate approval

```mermaid
sequenceDiagram
  participant W as worker
  participant A as api
  participant OP as operator
  W->>A: POST /api/gate/approvals {target_id,gate_name,required_action,context_data?}
  A->>A: target active -> blocked; exit 10 tanpa penalti
  A-->>W: 201 Approval (409 bila pending duplikat)
  OP->>A: resolve approved / rejected (modal Gate, konfirmasi)
  A->>A: approved -> target queued | rejected -> quarantined
  A->>A: event gate.resolved (+gate.blocked saat buat)
  Note over A: pending > 10 menit -> auto-reject + event gate.resolved timeout [DECISION D-15]
```

### 3.4 Kill switch

```mermaid
sequenceDiagram
  participant OP as operator
  participant A as api
  participant O as orchestrator
  OP->>A: POST /api/control/switch kill_switch_active=1 confirm=true (UI: ketik KILL)
  A->>A: switch=1; event critical + switch.changed
  O->>O: baca switch; gate/check -> deny untuk semua
  loop tiap run hidup
    O->>O: os.killpg(pgid, SIGTERM) -> grace 5s -> SIGKILL -> reap
    O->>O: target active -> queued tanpa penalti; run killed
  end
  O->>A: event worker.killed per run
```

### 3.5 Recovery setelah crash

```mermaid
sequenceDiagram
  participant O as orchestrator (startup)
  participant DB as control.db
  O->>DB: SELECT * FROM worker_runs WHERE status='running'
  loop tiap run
    O->>O: pgid masih hidup? ya -> killpg + tandai orphaned
  end
  O->>DB: target active tanpa run hidup -> hitung siklus gagal (aturan 6.1)
  O->>DB: event orchestrator.recovered {jumlah dipulihkan}
```

## 4. State Machine

Semua transisi terjadi dalam satu transaksi bersama event-nya; transisi ilegal → HTTP 409 + event `warn` `[SPEC]` ADD 6. Transisi hanya lewat fungsi terpusat; `UPDATE ... SET status` langsung dari handler dilarang (aturan keras #3).

### 4.1 `targets.status` `[SPEC]` ADD 6.1

| Dari | Ke | Pemicu | Aktor |
| --- | --- | --- | --- |
| (baru) | queued | POST /api/targets | operator |
| queued | active | claim atomik | orchestrator |
| active | completed | exit 0 dan semua area closed (dan minimal 1 area ada) | orchestrator |
| active | queued | siklus gagal, attempt < max (attempt+1) | orchestrator |
| active | quarantined | siklus gagal, attempt >= max; event circuit_breaker_tripped | orchestrator |
| active | blocked | worker membuat gate pending | API (saat gate dibuat) |
| active | queued | kill switch (TANPA penalti) | orchestrator |
| blocked | queued | gate approved | API |
| blocked | quarantined | gate rejected | API |
| any | quarantined | aksi operator + reason wajib | operator |
| quarantined | queued | requeue, attempt reset 0 | operator |
| completed | queued | rescan manual | operator |

```mermaid
stateDiagram-v2
  [*] --> queued: POST /api/targets
  queued --> active: claim atomik
  active --> completed: exit 0 + semua area closed
  active --> queued: siklus gagal, attempt<max
  active --> quarantined: siklus gagal, attempt>=max
  active --> blocked: gate pending
  active --> queued: kill switch / pause tanpa penalti
  blocked --> queued: gate approved
  blocked --> quarantined: gate rejected
  queued --> active: claim
  quarantined --> queued: requeue (reset attempts)
  completed --> queued: rescan manual
  any --> quarantined: operator + reason
```

Klarifikasi `[DECISION D-02]`: exit 10 (gate) tidak dihitung kegagalan. Pada tiap cycle yang berujung `queued`, `last_attempt_at` dipakai agar target lain mendapat giliran lebih dulu (anti-starvation) `[SPEC]` ADD 6.1.

### 4.2 `target_areas.status` `[SPEC]` ADD 6.2

`pending` → `probed` (worker selesai menguji) → `closed` (verdict wajib terisi). `pending`/`probed` → `blocked` (`blocker_reason` wajib). `blocked` → `pending` (blocker teratasi). Hanya `closed` yang dihitung progres. Target dengan area `blocked` tidak boleh `completed` `[OPEN: OQ-9]` (default tidak boleh).

```mermaid
stateDiagram-v2
  [*] --> pending: POST /areas
  pending --> probed: worker selesai menguji
  probed --> closed: verdict wajib terisi
  pending --> blocked: blocker_reason wajib
  probed --> blocked: blocker_reason wajib
  blocked --> pending: blocker teratasi
```

### 4.3 `findings.status` `[SPEC]` ADD 6.3

`draft` → `verifying` → `valid` atau `invalid`; `valid` → `submitted`. `invalid` → `verifying` hanya oleh operator (reopen).

Invarian keras: (1) `worker` hanya membuat `draft`; (2) `valid` hanya oleh `verifier`/`operator` dan hanya jika `verification_proof` + `raw_request_response` tidak kosong; (3) `submitted` hanya oleh `operator`; (4) `verified_at` terisi otomatis saat `valid`.

```mermaid
stateDiagram-v2
  [*] --> draft: POST /findings/ingest (worker)
  draft --> verifying: verifier mulai
  verifying --> valid: verifier/operator + proof + raw_rr tidak kosong
  verifying --> invalid: verifier/operator
  invalid --> verifying: operator reopen
  valid --> submitted: operator
```

### 4.4 `gate_approvals.status` `[SPEC]` ADD 6.4

`pending` → `approved` | `rejected`. Final, tidak bisa diubah. Hanya `operator` yang resolve. Satu gate pending per `(target_id, gate_name)` (unique index parsial `uq_gate_pending`).

```mermaid
stateDiagram-v2
  [*] --> pending: POST /api/gate/approvals (worker)
  pending --> approved: operator resolve
  pending --> rejected: operator resolve / auto-reject 10 menit
  approved --> [*]
  rejected --> [*]
```

## 5. Kontrak Worker `[DECISION D-10]`

Perintah (terbukti di produksi Hermes, V-02):

```
/opt/hermes/bin/hermes chat --query-file <prompt CP> --oneshot --run-budget <sec> --format stream-json --usage-file <tmp> -m <model> -s <skills>
```

Env wajib: `CP_API_URL, CP_WORKER_TOKEN, CP_TARGET_ID, CP_RUN_ID, CP_AGENT_ID` + variabel `bounty-env.sh`. Prompt worker = `controlplane/orchestrator/worker_prompt.md` milik CP, dirender dari DB (target, scope, area, gate history), bukan file marker `[DECISION D-18]`. Isi prompt & skill set = `[OPEN: OQ-1]`.

Exit code `[SPEC]` ADD 7.2:

| Code | Arti | Dampak |
| --- | --- | --- |
| 0 | Selesai normal | completed bila semua area closed, selain itu hitung gagal |
| 10 | Gate dibuat | target blocked, tanpa penalti |
| 20 | Pelanggaran scope | hitung gagal + event scope.violation (error) |
| 30 | Gagal sementara (jaringan/LLM gateway) | hitung gagal |
| lainnya | Crash | hitung gagal |

Model routing `[DECISION D-19]` (hanya model censored dari daftar 9router): repair default `deepseek-v4.1-flash` (Server_Regular); verifier/hakim independen `gemini-3.8-flash-high` (Server_Regular); override per-run (skills, model, provider, reasoning) dari adopsi D-12. Model uncensored dilarang.

## 6. WebSocket `/ws` `[SPEC]` ADD 9

- Auth: token lewat query `?token=` atau pesan pertama `{type: auth, token}`; tanpa auth valid dalam 5 dtk → tutup kode 4401.
- Server → client: `hello {last_event_id}`, `event {data: Event}`, `state {entity: target|gate|finding|switch, data}` (kanban tanpa polling), `ping` tiap 20 dtk.
- Client → server: `subscribe {filters:{target_id?, severity_min?}}`, `resume {since_id}` (backlog maks 500; sisanya REST `/api/events`), `pong`.
- Mekanisme `[DECISION]` ADD 9: API melakukan tail `pipeline_events` (`id > last_id` tiap 500 ms) dan menyiarkan; DB tetap SSOT, tanpa message broker.
- Backpressure: antrean per klien maks 1000 pesan; klien lambat diputus.
- Command ke worker: push lewat `state` bila worker terhubung WS; bila tidak, worker baca `GET /api/gate/check/{target_id}` saat heartbeat; ack = event `command.acked` `[DECISION D-14]`.

## 7. Keamanan

- Token disimpan sha256 (`api_tokens.token_hash`), ditampilkan sekali; matriks peran di `04-api-spec.md`; `/healthz` publik minimal tanpa token `[SPEC]` ADD 8.1.
- Kill/resolve hanya operator; `confirm:true` wajib untuk kill switch `[SPEC]` ADD 8.2.
- Kredensial gate: hanya `secret_ref` ke file `0600` di luar DB; redaksi otomatis saat ingest (`context_data`, `resolution_data` di-mask di UI dan log) `[DECISION F-09, ADD 5]`.
- Scope enforcement: semua tool wrapper memanggil validator glob terhadap `in_scope_hosts` target aktif sebelum trafik; pelanggaran = `scope.violation` + exit 20 `[SPEC]` ADD 7.8; cara pemasangan wrapper pada toolchain yang ada = `[OPEN: OQ-16]` (default wrapper + validator).
- `pipeline_events` append-only: trigger DB melarang UPDATE/DELETE `[DECISION D-13]`, aturan keras #8.
- CORS same-origin saja; bind `127.0.0.1` default; eksposur luar hanya reverse proxy TLS/VPN `[SPEC]` ADD 8.1 `[OPEN: OQ-5]`.
- Tidak ada eval/exec atas data dari DB atau target; input divalidasi ketat (slug regex, enum CHECK, `json_valid`) `[SPEC]` ADD 11.
- Rotasi kredensial dashboard Hermes yang pernah bocor = tindakan keamanan wajib `[OPEN: OQ-4 / I-01]`.

## 8. Deployment & Konfigurasi

Env dibaca di satu modul konfigurasi `[SPEC]` ADD 11: `CP_DB_PATH` (`/opt/data/control/control.db`), `CP_BIND`, `CP_PORT` (8791 `[DECISION D-08]`), `CP_MAX_WORKERS` (2 `[DECISION]` Fase 2), `CP_HEARTBEAT_TIMEOUT_S` (900), `CP_TICK_S` (5), `CP_KILL_GRACE_S` (5), `CP_LOG_LEVEL`, `CP_GATE_TIMEOUT_S` (600, D-15).

Deployment `[ASSUMPTION]` ADD 11 `[OPEN: OQ-13]`: dua unit systemd `controlplane-api` + `controlplane-orchestrator`, `Restart=on-failure`, `KillMode=control-group`; alternatif Docker wajib init tini agar zombie ter-reap. Migrasi: file SQL bernomor `controlplane/db/migrations/NNN_nama.sql`, tercatat di `schema_migrations`, lewat `cli migrate`; tanpa DDL ad-hoc runtime. Logging JSON terstruktur ke stdout; rahasia tidak pernah dilog. Backup harian `sqlite3 .backup`, retensi 14 salinan; retensi event 30 hari (kecuali `severity >= error`), usage 90 hari `[SPEC]` ADD 5.

Struktur direktori `[ASSUMPTION]` ADD 11:

```
controlplane/
  api/            # FastAPI app, routers, schemas Pydantic, auth, ws
  orchestrator/   # loop, claim, spawn, kill, breaker, recovery, worker_prompt.md
  db/             # koneksi, migrations/*.sql, queries
  verifier/       # replay deterministik PoC (profil ahmed)
  scope/          # validator scope glob + wrapper toolchain
  web/            # SPA React/Vite (build output disajikan dari /)
  cli.py          # token, migrate, backup, prune
tests/
docs/
AGENTS.md
```

## 9. Threat Model (singkat)

| Ancaman | Mitigasi |
| --- | --- |
| Split-brain (dua penulis status) | CP satu-satunya penulis `control.db`; Next.js lama frozen; `kanban.db` tidak ditulis `[DECISION D-09, D-16]` |
| Zombie/orphan process | process group + `killpg` + reap; fingerprint pid+start-time anti PID-recycle `[DECISION D-01, D-12]` |
| Scope escape (tool ke host luar) | wrapper validator glob sebelum trafik; exit 20; event `scope.violation` `[SPEC]` ADD 7.8 |
| Kebocoran rahasia | `secret_ref` file `0600`, redaksi saat ingest, mask UI/log; tanpa rahasia di log `[DECISION F-09]` |
| State corruption / transisi liar | state machine terpusat; ilegal → 409 + event warn; DB CHECK enum; append-only trigger |
| Finding valid tanpa bukti | invarian 6.3 + DB CHECK + gate deterministic evidence-locus `[DECISION D-17]` |
| XSS dari konten target/finding | escape di UI `[SPEC]` ADD 10 |
| WS tanpa auth | token wajib 5 dtk, kode tutup 4401 `[SPEC]` ADD 9 |
| Flood gate pending | unique index parsial `uq_gate_pending` |
| LLM hakim yang sama dengan worker | hakim independen model/profil terpisah `[DECISION D-17, D-19]` |

## 10. Kegagalan Mode

| Mode | Deteksi | Penanganan |
| --- | --- | --- |
| Worker hang | tidak ada heartbeat > 15 menit `[SPEC]` ADD 7.3 | status timeout, killpg, siklus gagal |
| LLM gateway down | exit 30 transient | hitung gagal; breaker; usage `deepseek-v4.1-flash`/`gemini-3.8-flash-high` fallback tier `[DECISION D-19]` |
| DB lock | sqlite busy | `busy_timeout=5000`, transaksi pendek, `BEGIN IMMEDIATE` |
| API crash | systemd | `Restart=on-failure`; run hidup tidak terpengaruh (orchestrator terpisah) |
| Orchestrator crash | startup | recovery 3.5; `orchestrator.recovered` |
| Kill switch aktif tidak sengaja | operator | reset hanya lewat aksi eksplisit `[SPEC]` ADD 7.5 |
| Klien WS lambat | antrean > 1000 | putus koneksi; resume via `since_id` |
| Gate macet | timeout 10 menit | auto-reject + event `[DECISION D-15]` |

## 11. Referensi

`03-database-schema.md` (DDL final + ERD), `04-api-spec.md` + `openapi.yaml` (kontrak), `01-PRD.md` (user story), `06-implementation-plan.md` (task), `00-decision-log.md` (D-01..D-19), `00-open-questions.md` (OQ).
