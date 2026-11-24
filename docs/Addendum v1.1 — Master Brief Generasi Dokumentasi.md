# Addendum v1.1 — Master Brief Generasi Dokumentasi

**Pendamping:** `control_plane_web_app_specification.md` (selanjutnya disebut SPEC-A). **Audiens:** AI agent pembuat dokumentasi. **Bahasa output:** prosa Indonesia, identifier kode (tabel, kolom, endpoint) tetap Inggris.

## 0. Protokol Kerja Agent (WAJIB DIBACA PERTAMA)

Input agent: (A) SPEC-A, (B) dokumen ini. Jika keduanya bertentangan, **dokumen ini menang**, dan konfliknya wajib dicatat di `docs/00-decision-log.md`.

**Fase 1 — Baca.** Baca SPEC-A dan seluruh addendum ini sebelum menulis apa pun.

**Fase 2 — Klarifikasi.** Kumpulkan semua pertanyaan di Bagian 12, lalu ajukan ke pengguna dalam **satu batch** beserta default yang diusulkan. Item bertanda 🔴 adalah blocker: jangan menulis dokumen yang bergantung padanya sebelum dijawab. Item 🟡 boleh dilanjutkan memakai default, asalkan ditandai `[ASSUMPTION]`.

**Fase 3 — Generasi.** Hasilkan dokumen sesuai urutan Bagian 1.

**Fase 4 — Konsistensi.** Jalankan checklist Bagian 15, lalu laporkan ringkasan hasil dan pertanyaan yang masih terbuka.

**Aturan anti-halusinasi.** Setiap klaim non-trivial diberi tag:

- `[SPEC]` = berasal dari SPEC-A
- `[DECISION]` = keputusan di addendum ini
- `[ASSUMPTION]` = tebakan agent, harus bisa diubah pengguna
- `[OPEN]` = belum diketahui, dicatat di `docs/00-open-questions.md`

Jangan mengarang nama tabel, kolom, endpoint, angka SLA, atau nama library yang tidak ada di SPEC-A atau addendum tanpa tag `[ASSUMPTION]`. Bila ragu, tanyakan.

## 1. Deliverables

| # | File | Isi inti |
| --- | --- | --- |
| 1 | `docs/01-PRD.md` | Masalah, tujuan, persona, user story, cakupan MVP, metrik |
| 2 | `docs/02-technical-design.md` | Arsitektur, komponen, alur data, state machine, keamanan, deployment |
| 3 | `docs/03-database-schema.md` | DDL final, ERD (Mermaid), indeks, aturan migrasi, retensi |
| 4 | `docs/04-api-spec.md` + `docs/openapi.yaml` | Kontrak REST + WebSocket lengkap |
| 5 | `AGENTS.md` (root), `CLAUDE.md`, `.cursorrules` | Aturan kerja agent saat membangun kode |
| 6 | `docs/06-implementation-plan.md` | Milestone, task, dependensi, Definition of Done |
| + | `docs/00-decision-log.md`, `docs/00-open-questions.md` | Jejak keputusan dan pertanyaan terbuka |

**Acceptance criteria per dokumen**

- **PRD:** setiap user story punya ID (`US-xx`) dan acceptance criteria berformat Given/When/Then; setiap fitur di Bagian 5 SPEC-A terpetakan ke minimal satu user story; ada bagian non-goals.
- **Technical Design:** memuat diagram komponen dan sequence (Mermaid) untuk: claim target, siklus worker, gate approval, kill switch, recovery setelah crash; semua state machine Bagian 6 ada; ada bagian threat model singkat.
- **DB Schema:** DDL dapat dijalankan apa adanya pada SQLite; ERD Mermaid mencakup semua tabel; setiap kolom bertipe enum punya CHECK constraint dan tabel nilai; ada kebijakan migrasi dan retensi.
- **API Spec:** setiap endpoint punya role, parameter, skema request/response, kode status, dan contoh; `openapi.yaml` valid (OpenAPI 3.1) dan konsisten dengan model Pydantic; daftar `event_type` lengkap.
- **Agent file:** `AGENTS.md` berisi perintah build/test/run yang benar-benar ada, aturan keras (Bagian 13), dan peta direktori; `CLAUDE.md` dan `.cursorrules` hanya menunjuk ke `AGENTS.md`.
- **Implementation Plan:** setiap task punya ID, estimasi, dependensi, file yang disentuh, dan kriteria selesai yang dapat dites; critical path ditandai.

## 2. Peran dan Glosarium

| Peran | Keterangan |
| --- | --- |
| `operator` | Manusia yang mengoperasikan dashboard (approve gate, kill switch, tambah target) |
| `worker` | Proses agent LLM (Hermes) yang mengaudit satu target |
| `verifier` | Proses deterministik yang mereproduksi PoC `[OPEN: Q6]` |
| `orchestrator` | Daemon Python yang mengklaim target, men-spawn dan mematikan proses |
| `viewer` | Akses baca saja ke dashboard |

Istilah: **cycle** = satu eksekusi worker terhadap satu target dari spawn sampai exit. **run** = satu baris `worker_runs`. **gate** = titik berhenti yang butuh keputusan manusia atau mesin.

## 3. Konteks Produk (bahan PRD)

**Tujuan `[SPEC]`:** satu control plane tunggal untuk pipeline audit keamanan otonom: status satu sumber (SQLite), siklus proses deterministik, quarantine otomatis, dan gate persetujuan manusia.

**Non-goals `[DECISION]`:** bukan platform multi-tenant; bukan pengganti tool scanner (nuclei, katana, httpx, naabu, bbot tetap dipakai); tidak melakukan pengiriman laporan otomatis ke platform bounty pada MVP `[OPEN: Q11]`.

**Persona:** (1) Operator tunggal yang memantau banyak target dan menyelesaikan gate; (2) Reviewer yang men-triage temuan; (3) AI worker sebagai konsumen API (bukan manusia, tetapi tetap persona sistem).

**Daftar user story minimum (PRD wajib memperluas):**

- US-01 Operator mendaftarkan target beserta scope.
- US-02 Operator melihat kanban target dan progres area.
- US-03 Operator menyelesaikan gate (captcha manual, session auth, scope baru).
- US-04 Operator menekan kill switch dengan konfirmasi dan semua proses mati tuntas.
- US-05 Sistem mengkarantina target yang gagal berulang tanpa memblokir target lain.
- US-06 Reviewer men-triage temuan dengan split view laporan dan raw request/response.
- US-07 Operator melihat log realtime dan riwayat event.
- US-08 Sistem pulih otomatis setelah orchestrator crash tanpa proses yatim.
- US-09 Operator meminta ulang (requeue) target karantina.

**Metrik sukses `[ASSUMPTION]`:** nol proses yatim setelah kill/crash; target hang terdeteksi < 20 menit; tidak ada temuan berstatus `valid` tanpa bukti; dashboard menampilkan event < 2 detik setelah ditulis.

## 4. Keputusan Teknis Default

| Area | Keputusan | Status |
| --- | --- | --- |
| Bahasa/runtime | Python 3.11+ | `[DECISION]` |
| API | FastAPI + Uvicorn, Pydantic v2, satu proses ASGI di port 8790 | `[SPEC]` |
| Akses DB | `sqlite3` stdlib atau `aiosqlite`, SQL manual (tanpa ORM berat) | `[ASSUMPTION]` |
| Proses | Dua proses terpisah: `controlplane-api` dan `controlplane-orchestrator`, berbagi `control.db` | `[DECISION]` |
| Frontend | SPA tanpa build step (ES modules + vanilla JS atau Preact via import map) | `[OPEN: Q1]` |
| Waktu | Disimpan UTC. API mengeluarkan ISO-8601 dengan akhiran `Z` | `[DECISION]` |
| ID | UUID v4 untuk findings, approvals, runs; slug untuk targets | `[DECISION]` |
| Spawn proses | `subprocess.Popen(..., start_new_session=True)` | `[DECISION]` |

Catatan spawn: SPEC-A menyebut `preexec_fn=os.setpgrp`. `preexec_fn` tidak aman pada proses multi-thread. `start_new_session=True` (setsid) menghasilkan isolasi process group yang setara sehingga `os.killpg(pgid)` tetap berlaku. Catat ini di decision log.

Konkurensi SQLite: dua proses menulis ke DB yang sama. Wajib: transaksi pendek, `BEGIN IMMEDIATE` untuk write multi-statement, `busy_timeout=5000`, tanpa transaksi terbuka melewati `await` atau pemanggilan jaringan.

## 5. Penambahan dan Perbaikan Skema Database

Agent wajib menggabungkan ini ke DDL SPEC-A dan menuliskan versi final di `03-database-schema.md`.

```sql
-- Kolom tambahan
ALTER TABLE targets ADD COLUMN quarantine_reason TEXT;
ALTER TABLE targets ADD COLUMN quarantined_at TIMESTAMP;
ALTER TABLE pipeline_events ADD COLUMN run_id TEXT;

-- Runs: sumber untuk /healthz, liveness, dan recovery
CREATE TABLE IF NOT EXISTS worker_runs (
  id TEXT PRIMARY KEY,
  target_id TEXT NOT NULL REFERENCES targets(id),
  role TEXT NOT NULL CHECK (role IN ('worker','verifier')),
  pid INTEGER, pgid INTEGER,
  status TEXT NOT NULL DEFAULT 'running'
    CHECK (status IN ('running','succeeded','failed','timeout','killed','orphaned')),
  exit_code INTEGER,
  started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  last_heartbeat_at TIMESTAMP,
  ended_at TIMESTAMP,
  end_reason TEXT
);

-- Auth
CREATE TABLE IF NOT EXISTS api_tokens (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  role TEXT NOT NULL CHECK (role IN ('operator','worker','verifier','viewer')),
  token_hash TEXT NOT NULL UNIQUE,      -- sha256 hex, token mentah tidak pernah disimpan
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  last_used_at TIMESTAMP,
  revoked_at TIMESTAMP
);

-- Rate limit / token usage untuk header dashboard
CREATE TABLE IF NOT EXISTS usage_counters (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  window_start TIMESTAMP NOT NULL,
  provider TEXT NOT NULL,
  tokens_in INTEGER DEFAULT 0, tokens_out INTEGER DEFAULT 0, requests INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS schema_migrations (
  version INTEGER PRIMARY KEY, applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Integritas
CREATE UNIQUE INDEX IF NOT EXISTS uq_gate_pending
  ON gate_approvals(target_id, gate_name) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS idx_findings_filter ON findings(target_id, status, bug_class);
CREATE INDEX IF NOT EXISTS idx_runs_status ON worker_runs(status);
```

**Wajib di DDL final:** `CHECK` constraint untuk semua kolom enum (`targets.status`, `target_areas.status`, `findings.status`, `findings.severity`, `gate_approvals.status`, `pipeline_events.severity`) sesuai nilai di SPEC-A; `CHECK (json_valid(...))` untuk kolom JSON (`in_scope_hosts`, `bug_classes`, `payload`, `context_data`, `resolution_data`); `ON DELETE` behavior dijelaskan eksplisit per FK. `gate_approvals.target_id` dan `findings.area_id` perlu keputusan CASCADE atau RESTRICT.

**Kredensial `[OPEN: Q8]`:** `context_data` dan `resolution_data` bisa berisi session cookie atau token. Default: dilarang menyimpan kredensial mentah di kolom ini. Simpan sebagai referensi (`secret_ref`) ke file rahasia berizin `0600` di luar DB, atau terenkripsi. Masking otomatis saat ditampilkan di UI dan log.

**Retensi `[ASSUMPTION]`:** `pipeline_events` dipangkas setelah 30 hari kecuali `severity >= error`; `usage_counters` 90 hari; backup harian memakai `sqlite3 .backup` dengan retensi 14 salinan.

## 6. State Machine

Setiap transisi di luar tabel ini **ditolak** (HTTP 409) dan dicatat sebagai event `warn`. Semua transisi terjadi di dalam satu transaksi bersama event-nya.

### 6.1 `targets.status`

| Dari | Ke | Pemicu | Aktor |
| --- | --- | --- | --- |
| (baru) | queued | POST /api/targets | operator |
| queued | active | claim atomik (Bagian 7.1) | orchestrator |
| active | completed | exit 0 dan semua area `closed` (dan minimal 1 area ada) | orchestrator |
| active | queued | siklus gagal, `attempt_count` < `max_attempts` (attempt +1) | orchestrator |
| active | quarantined | siklus gagal, `attempt_count` >= `max_attempts`; event `circuit_breaker_tripped` | orchestrator |
| active | blocked | worker membuat gate pending | API (saat gate dibuat) |
| active | queued | kill switch (TANPA penalti attempt) | orchestrator |
| blocked | queued | gate `approved` | API |
| blocked | quarantined | gate `rejected` `[OPEN: Q10]` | API |
| any | quarantined | aksi operator + `reason` wajib | operator |
| quarantined | queued | requeue, `attempt_count` di-reset 0, dicatat | operator |
| completed | queued | rescan manual | operator |

**Klarifikasi atas SPEC-A 3.3 `[DECISION]`:** siklus yang berakhir karena gate (exit code 10) tidak dihitung kegagalan. Pada setiap cycle yang berujung `queued`, `last_attempt_at` dipakai agar target lain mendapat giliran lebih dulu (anti-starvation).

### 6.2 `target_areas.status`

`pending` → `probed` (worker selesai menguji) → `closed` (verdict wajib terisi). `pending` atau `probed` → `blocked` (blocker\_reason wajib). `blocked` → `pending` (blocker teratasi). Hanya `closed` yang dihitung sebagai progres. Target dengan area `blocked` tidak boleh `completed` `[OPEN: Q9]`.

### 6.3 `findings.status`

`draft` → `verifying` → `valid` atau `invalid`; `valid` → `submitted`. `invalid` → `verifying` hanya oleh operator (reopen). **Invarian keras:** (1) `worker` hanya boleh membuat `draft`; (2) `valid` hanya boleh diset `verifier` atau `operator`, dan hanya jika `verification_proof` dan `raw_request_response` tidak kosong; (3) `submitted` hanya oleh `operator`; (4) `verified_at` diisi otomatis saat `valid`.

### 6.4 `gate_approvals.status`

`pending` → `approved` atau `rejected`. Final, tidak bisa diubah. Hanya `operator` yang boleh me-resolve. Satu gate pending per (`target_id`, `gate_name`).

## 7. Kontrak Orchestrator

### 7.1 Loop dan klaim atomik

Tick setiap 5 detik. Urutan per tick: (1) baca switches; (2) deteksi worker timeout dan exit; (3) terapkan circuit breaker; (4) jika `scheduler_status=active`, `drain_mode=0`, `kill_switch_active=0`, dan slot tersedia (`MAX_WORKERS`, default 1 `[OPEN: Q2]`), klaim target.

```sql
BEGIN IMMEDIATE;
UPDATE targets
   SET status='active', last_attempt_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP
 WHERE id = (SELECT id FROM targets WHERE status='queued'
             ORDER BY COALESCE(last_attempt_at,'1970-01-01') ASC, created_at ASC LIMIT 1)
RETURNING *;
COMMIT;
```

Setelah klaim: insert `worker_runs`, spawn proses, simpan `pid` dan `pgid`, emit `task.started`. Butuh SQLite >= 3.35 (RETURNING).

### 7.2 Kontrak worker `[OPEN: Q3]`

Orchestrator memberi worker lewat environment: `CP_API_URL`, `CP_WORKER_TOKEN`, `CP_TARGET_ID`, `CP_RUN_ID`, `CP_AGENT_ID`, ditambah variabel dari `bounty-env.sh`. Perintah persis untuk menjalankan Hermes dan prompt awalnya belum ada di SPEC-A: **agent wajib menanyakan**.

Kontrak exit code `[DECISION, usulan]`:

| Code | Arti | Dampak |
| --- | --- | --- |
| 0 | Selesai normal | completed jika semua area closed, selain itu hitung gagal |
| 10 | Gate dibuat, menunggu operator | target `blocked`, tanpa penalti |
| 20 | Pelanggaran scope | hitung gagal + event `scope.violation` (error) |
| 30 | Gagal sementara (jaringan/LLM gateway) | hitung gagal |
| lainnya | Crash | hitung gagal |

### 7.3 Heartbeat dan liveness

Worker mengirim event `worker.heartbeat` (dengan `run_id`) tiap 60 detik lewat `POST /api/telemetry/event`. Orchestrator menyalin ke `worker_runs.last_heartbeat_at`. Jika tidak ada event dari run tersebut > 15 menit `[SPEC]`: status `timeout`, matikan process group, hitung sebagai siklus gagal. Saat `gate/check` mengembalikan `hold`, worker wajib tetap mengirim heartbeat.

### 7.4 Pemutusan proses (versi lengkap)

```python
import os, signal, time

def kill_process_group(proc, pgid, grace=5.0):
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            break              # leader sudah di-reap
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.2)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    if proc is not None:
        proc.wait(timeout=5)   # reap, hindari zombie
```

Larangan: `pkill -f` tanpa anchor, `killall`, dan mematikan berdasarkan nama proses.

### 7.5 Semantik switch

| Switch | Efek |
| --- | --- |
| `scheduler_status=paused` | Tidak ada klaim baru. Worker berjalan tetap hidup, tetapi `gate/check` menjawab `hold` |
| `drain_mode=1` | Tidak ada klaim baru. Worker berjalan dibiarkan selesai. `gate/check` tetap `allow` untuk target aktif |
| `kill_switch_active=1` | Tidak ada klaim baru. Semua process group langsung dimatikan (Bagian 7.4). Target `active` kembali `queued` tanpa penalti. `gate/check` menjawab `deny`. Event `critical`. Reset hanya lewat aksi operator eksplisit |

### 7.6 Recovery saat startup

Saat orchestrator mulai: (1) untuk setiap `worker_runs` berstatus `running`, cek apakah `pgid` masih hidup; jika ya, matikan; tandai `orphaned`; (2) target `active` tanpa run hidup diperlakukan sebagai siklus gagal (aturan 6.1); (3) emit `orchestrator.recovered` dengan jumlah yang dipulihkan.

### 7.7 Verifier `[OPEN: Q6]`

SPEC-A menyebut Verifier Tree (Ahmed) tanpa definisi. Default `[ASSUMPTION]`: proses terpisah (`role=verifier`) yang di-spawn orchestrator ketika ada finding `verifying`; ia memutar ulang `raw_request_response` secara deterministik terhadap host yang ada di `in_scope_hosts`, lalu mengisi `verification_proof`. Agent wajib menanyakan identitas dan metode verifier.

### 7.8 Enforcement scope `[OPEN: Q16]`

`in_scope_hosts` hanya berguna jika dipaksakan. Default `[DECISION]`: semua tool wrapper di toolchain memanggil validator scope (glob match terhadap `in_scope_hosts` target aktif) sebelum mengirim trafik. Host di luar scope ditolak, dicatat sebagai `scope.violation`, dan worker keluar dengan code 20. Agent wajib menanyakan cara pemasangan wrapper pada tool yang ada.

## 8. Kontrak API

### 8.1 Konvensi

- Base path `/api`, JSON, UTF-8, waktu ISO-8601 UTC.
- **Error:** body `{ error: { code: string, message: string, details?: object } }`. Kode status: 400 validasi, 401 tidak terautentikasi, 403 peran tidak cukup, 404 tidak ada, 409 transisi state tidak valid atau duplikat, 422 body tidak lolos skema, 503 DB tidak tersedia.
- **Paginasi:** `limit` (default 50, maks 200) dan `offset`. Respons list: `{ items: [...], total: number }`. Untuk event gunakan `since_id` (cursor).
- **Auth:** header `Authorization: Bearer <token>`. Token dibuat lewat CLI (`python -m controlplane.cli token create --name X --role R`), ditampilkan sekali, disimpan sebagai hash. Matriks peran di 8.2. `/healthz` publik dan hanya mengembalikan informasi minimal bila tanpa token.
- **Audit:** setiap aksi operator menulis event dengan `agent_id = operator:<nama token>`.
- **Jaringan:** bind `127.0.0.1` secara default; eksposur luar hanya lewat reverse proxy TLS atau VPN `[OPEN: Q5]`. CORS: same-origin saja.

### 8.2 Endpoint

Peran: **O**=operator, **W**=worker, **V**=verifier, **R**=viewer (semua peran dapat membaca kecuali dinyatakan lain; operator mencakup viewer).

| Method + Path | Peran | Request | Response sukses |
| --- | --- | --- | --- |
| GET `/healthz` | publik | - | `{ status, db, orchestrator: { state, pid, workers: [{ run_id, target_id, pid, pgid }] }, version }` |
| GET `/api/targets` | R+ | query: `status`, `q`, `limit`, `offset` | list Target (lihat 8.3) |
| POST `/api/targets` | O | `{ id, program_name, platform, asset_type, primary_host, in_scope_hosts[], login_required?, login_gate_note?, max_attempts? }` | 201 Target. 409 bila id sudah ada. `id` harus cocok `^[a-z0-9][a-z0-9-]{1,62}$` |
| GET `/api/targets/{id}` | R+ | - | Target + `areas[]` |
| PATCH `/api/targets/{id}` | O | sebagian dari: `in_scope_hosts`, `max_attempts`, `login_gate_note` | Target |
| POST `/api/targets/{id}/quarantine` | O | `{ reason }` (wajib) | Target |
| POST `/api/targets/{id}/requeue` | O | `{ reset_attempts: boolean }` | Target |
| GET `/api/targets/{id}/areas` | R+ | - | `{ items: Area[] }` |
| POST `/api/targets/{id}/areas` | W | `{ id, scope, bug_classes[] }` | 201 Area (discovery) |
| PATCH `/api/areas/{id}` | W, O | `{ status, blocker_reason?, verdict? }` | Area. Validasi 6.2 |
| GET `/api/gate/check/{target_id}` | W | - | `{ decision: allow/hold/deny, reason_code, message, retry_after_seconds? }` selalu HTTP 200 |
| GET `/api/gate/approvals` | R+ | query: `status`, `target_id` | list Approval |
| POST `/api/gate/approvals` | W | `{ target_id, gate_name, required_action, context_data? }` | 201 Approval, target menjadi `blocked`. 409 bila sudah ada gate pending yang sama |
| POST `/api/gate/approvals/{id}/resolve` | O | `{ decision: approved/rejected, resolution_data? }` | Approval. Transisi target sesuai 6.1 |
| GET `/api/findings` | R+ | query: `target_id`, `bug_class`, `severity`, `status`, `limit`, `offset` | list Finding ringkas |
| GET `/api/findings/{id}` | R+ | - | Finding penuh (PoC, raw request/response, proof) |
| POST `/api/findings/ingest` | W | `{ target_id, area_id?, title, bug_class, severity, poc_markdown, raw_request_response? }` | 201, status selalu `draft` |
| PATCH `/api/findings/{id}/status` | V, O | `{ status, verification_proof? }` | Finding. Invarian 6.3 |
| POST `/api/telemetry/event` | W, V | `{ target_id?, agent_id, run_id?, event_type, severity?, payload }` | 201 `{ id }` |
| GET `/api/events` | R+ | query: `target_id`, `event_type`, `severity`, `since_id`, `limit` | `{ items: Event[], last_id }` |
| GET `/api/control/switches` | R+ | - | `{ scheduler_status, kill_switch_active, drain_mode }` |
| POST `/api/control/switch` | O | `{ key, value, confirm: true }` | status baru. Nilai valid: `scheduler_status` active/paused; `kill_switch_active` 0/1; `drain_mode` 0/1. `confirm` wajib true untuk kill switch |
| GET `/api/runs` | R+ | query: `status`, `target_id` | list Run |
| POST `/api/runs/{id}/stop` | O | - | Run |
| GET `/api/usage` | R+ | - | `{ window, tokens_in, tokens_out, requests, limit? }` `[OPEN: Q7]` |

Catatan: SPEC-A menulis `/api/gate/approvals` sebagai `GET/POST` tanpa mekanisme resolve; addendum ini menambahkan endpoint `resolve`. Endpoint di luar daftar SPEC-A (detail target, areas, runs, events, switches, usage, PATCH) dibutuhkan UI dan wajib dicatat sebagai penambahan di decision log.

### 8.3 Objek utama

- **Target:** semua kolom `targets` (`in_scope_hosts` sebagai array), ditambah `areas_total`, `areas_closed`, `progress_pct`, `pending_gate_id` (nullable).
- **Area:** kolom `target_areas` dengan `bug_classes` sebagai array.
- **Event:** `{ id, target_id, agent_id, run_id, event_type, severity, payload (object), created_at }`.
- **Run:** kolom `worker_runs`.

Agent wajib mendefinisikan model Pydantic untuk semua objek di atas dan menurunkan `openapi.yaml` darinya.

### 8.4 Registry `event_type` awal

`task.started`, `task.completed`, `worker.heartbeat`, `worker.timeout`, `worker.killed`, `tool.call`, `finding.created`, `finding.status_changed`, `gate.blocked`, `gate.resolved`, `circuit_breaker_tripped`, `scope.violation`, `switch.changed`, `target.status_changed`, `orchestrator.recovered`. Penambahan jenis baru wajib masuk registry.

## 9. Protokol WebSocket `/ws`

- **Auth:** token lewat query `?token=` atau pesan pertama `{ type: auth, token }`. Tanpa auth valid dalam 5 detik, koneksi ditutup (kode 4401).
- **Server → client:** `hello` `{ last_event_id }`; `event` `{ data: Event }`; `state` `{ entity: target/gate/finding/switch, data }` untuk memperbarui kanban tanpa polling; `ping` tiap 20 detik.
- **Client → server:** `subscribe` `{ filters: { target_id?, severity_min? } }`; `resume` `{ since_id }` (backlog maksimal 500 event, sisanya lewat REST `/api/events`); `pong`.
- **Mekanisme broadcast `[DECISION]`:** karena orchestrator adalah proses terpisah, proses API melakukan tail terhadap `pipeline_events` (query `id > last_id` tiap 500 ms) dan menyiarkan ke klien. DB tetap SSOT; tidak ada message broker.
- **Backpressure:** antrean per klien dibatasi 1000 pesan; klien lambat diputus.

## 10. Spesifikasi Frontend

SPA disajikan dari `/`. Stack mengikuti jawaban `[OPEN: Q1]`; default tanpa build step. Tema gelap, responsif, aksesibel dasar (label, fokus keyboard).

| Komponen | Sumber data | Perilaku wajib |
| --- | --- | --- |
| Global Control Header | `/healthz`, `/api/control/switches`, `/api/usage`, WS | Status orchestrator, tombol kill switch dengan dialog konfirmasi (ketik `KILL`), tombol pause/drain |
| Kanban Target | `/api/targets`, WS `state` | 5 kolom sesuai SPEC-A; kartu menampilkan `progress_pct`, attempt `n/max`, badge gate pending; kolom Blocked memuat target `blocked` |
| Gate Modal | `/api/gate/approvals`, resolve | Form dinamis per `gate_name` (input token manual, approve scope dengan diff host, konfirmasi PoC); field sensitif di-mask |
| Triage Deck | `/api/findings` | Filter bug class dan severity; split view markdown (kiri) dan raw request/response (kanan); aksi verify/invalid/submit sesuai peran |
| Log Stream | WS, `/api/events` | Terminal-like, maksimal 2000 baris di memori, filter severity, jeda auto-scroll, reconnect dengan backoff dan `resume` |

Token operator dimasukkan pada layar login, disimpan di `sessionStorage`, bukan `localStorage`. Semua teks dari event/finding harus di-escape (cegah XSS dari konten target yang di-render).

## 11. Persyaratan Non-Fungsional

**Struktur direktori usulan `[ASSUMPTION]`:**

```
controlplane/
  api/        # FastAPI app, routers, schemas (Pydantic), auth, ws
  orchestrator/  # loop, claim, spawn, kill, recovery, breaker
  db/         # koneksi, migrations/*.sql (NNN_nama.sql), queries
  verifier/
  scope/      # validator scope + wrapper tool
  cli.py      # token, migrate, backup
  web/        # aset SPA
tests/
docs/
AGENTS.md
```

**Konfigurasi (env):** `CP_DB_PATH` (default `/opt/data/control/control.db`), `CP_BIND`, `CP_PORT` (8790), `CP_MAX_WORKERS`, `CP_HEARTBEAT_TIMEOUT_S` (900), `CP_TICK_S` (5), `CP_KILL_GRACE_S` (5), `CP_LOG_LEVEL`. Semua dibaca di satu modul konfigurasi.

**Deployment `[OPEN: Q13]`:** default dua unit systemd (`controlplane-api`, `controlplane-orchestrator`) dengan `Restart=on-failure`, `KillMode=control-group`. Alternatif Docker harus memakai init (tini) agar zombie ter-reap.

**Migrasi:** file SQL bernomor, dicatat di `schema_migrations`, dijalankan lewat `cli migrate`; tanpa DDL ad-hoc di runtime.

**Logging:** log terstruktur JSON ke stdout; rahasia (token, cookie) tidak pernah dilog.

**Pengujian wajib:** (1) unit test untuk semua transisi state machine, termasuk transisi ilegal; (2) test race klaim: N thread klaim paralel, tiap target hanya diklaim sekali; (3) test kill: spawn proses yang melahirkan child dan cucu, setelah kill tidak ada yang tersisa; (4) test recovery setelah crash; (5) test auth per peran; (6) test WS resume; (7) test invarian finding `valid`.

**Keamanan checklist:** token di-hash; endpoint kill/approval hanya operator; validasi input ketat; escape konten di UI; DB dan file rahasia berizin `0600`; tidak ada eval/exec atas data dari DB atau target.

**Skala `[OPEN: Q14]`:** asumsi awal 1 operator, <= 500 target, <= 100 ribu event per hari.

## 12. Pertanyaan Terbuka (agent WAJIB menanyakan ke pengguna)

Prioritas 🔴 = blocker, 🟡 = boleh pakai default dengan tag `[ASSUMPTION]`.

| ID | Pri | Pertanyaan | Default usulan |
| --- | --- | --- | --- |
| Q1 | 🟡 | Stack frontend: vanilla, Preact tanpa build, atau React/Vite? | Vanilla/Preact tanpa build |
| Q2 | 🟡 | Berapa worker paralel (`MAX_WORKERS`)? | 1 |
| Q3 | 🔴 | Perintah persis menjalankan Hermes worker, argumen, prompt awal, lokasi profil | Tidak ada, harus ditanyakan |
| Q4 | 🔴 | Siapa yang mengisi `target_areas` (worker saat discovery atau tahap pra-proses orchestrator)? | Worker lewat `POST /areas` |
| Q5 | 🔴 | Model auth dan eksposur: satu operator atau banyak? Localhost, VPN, atau internet publik? | Satu operator, localhost + reverse proxy |
| Q6 | 🔴 | Apa itu Verifier (Ahmed) dan bagaimana ia memverifikasi PoC? | Replay deterministik, lihat 7.7 |
| Q7 | 🟡 | Sumber data rate limit dan token usage (gateway 9router)? Adakah API-nya? | Worker melaporkan usage lewat event |
| Q8 | 🟡 | Penyimpanan kredensial/session dari gate: terenkripsi atau referensi file? | Referensi file `0600` |
| Q9 | 🟡 | Bolehkah target `completed` bila ada area `blocked`? | Tidak boleh |
| Q10 | 🟡 | Gate `rejected` membuat target karantina atau kembali queued? | Karantina |
| Q11 | 🟡 | Apakah `submitted` hanya penanda manual atau terintegrasi API platform (HackerOne/Bugcrowd)? | Penanda manual |
| Q12 | 🟡 | Kebijakan retensi event dan backup? | Lihat Bagian 5 |
| Q13 | 🟡 | Deployment: systemd atau Docker? OS dan versi SQLite? | systemd, SQLite >= 3.35 |
| Q14 | 🟡 | Skala target dan volume event? | Lihat Bagian 11 |
| Q15 | 🟡 | Bahasa dokumen output (Indonesia atau Inggris)? | Prosa Indonesia, identifier Inggris |
| Q16 | 🔴 | Bagaimana enforcement scope dipasang pada toolchain (nuclei, katana, httpx, naabu, bbot)? | Wrapper + validator, lihat 7.8 |
| Q17 | 🟡 | Ukuran tim dan target waktu (untuk estimasi implementation plan)? | 1 developer + AI agent |
| Q18 | 🟡 | Apakah kontrak exit code 7.2 dapat diimplementasikan di Hermes? | Ya |

## 13. Konten Wajib `AGENTS.md`

Agent menulis file ini berdasarkan keputusan akhir. Struktur dan aturan keras:

1. **Ringkasan proyek** (3 kalimat) dan tautan ke `docs/`.
2. **Perintah**: setup, migrate, run api, run orchestrator, test, lint. Hanya perintah yang terbukti ada.
3. **Peta direktori** (dari Bagian 11 versi final).
4. **Aturan keras:**
   - Dilarang menyimpan status di file flat (`targets.json`, `state.json`, marker `NEED_WORK`, `BLOCKED.md`). Semua persistensi lewat SQLite WAL.
   - Semua spawn proses memakai process group; mati lewat `os.killpg`. Dilarang `pkill -f` tanpa anchor.
   - Transisi state hanya lewat fungsi state machine terpusat; dilarang `UPDATE ... SET status` langsung dari handler.
   - Dilarang menandai finding `valid` tanpa bukti request/response.
   - Dilarang menjalankan tool terhadap host di luar `in_scope_hosts`.
   - Dilarang mencatat rahasia ke log, DB, atau dokumen.
   - Perubahan skema hanya lewat file migrasi bernomor.
   - Toolchain deterministik (nuclei, katana, httpx, naabu, bbot) tidak diganti oleh LLM; LLM hanya untuk penalaran, triage, dan drafting.
5. **Definition of Done** per task: tes lulus, lint bersih, dokumen terkait diperbarui, decision log diisi bila ada penyimpangan.
6. **Protokol bertanya:** jika persyaratan tidak jelas atau ada `[OPEN]`, berhenti dan tanyakan; jangan menebak.
7. **Kebiasaan commit:** commit kecil per task ID.

`CLAUDE.md` cukup berisi `@AGENTS.md`; `.cursorrules` berisi satu paragraf yang menunjuk ke `AGENTS.md`.

## 14. Kerangka Implementation Plan

Format task: `ID | judul | estimasi | depends_on | file disentuh | Definition of Done (dapat dites)`. Agent memecah setiap milestone menjadi task 0,5 sampai 2 hari dan menandai critical path.

| Milestone | Isi | Gerbang keluar |
| --- | --- | --- |
| M0 | Scaffold repo, tooling, CI lokal, `AGENTS.md` | `make test` jalan (kosong) |
| M1 | Lapisan DB: koneksi, PRAGMA, migrasi, DDL final, seed switches | Migrasi idempoten, CHECK constraint teruji |
| M2 | Auth + API inti: health, targets, events, switches, CLI token | Tes auth per peran lulus |
| M3 | State machine terpusat + areas + gate API | Semua transisi 6.1 sampai 6.4 teruji |
| M4 | Orchestrator: klaim atomik, spawn, heartbeat, timeout, kill, breaker, recovery | Tes race, kill, recovery lulus |
| M5 | Findings + ingest + verifier + invarian `valid` | Tidak ada jalur ke `valid` tanpa bukti |
| M6 | WebSocket: tail event, resume, backpressure | Event tampil < 2 detik |
| M7 | Frontend SPA 5 komponen | Alur end-to-end di browser |
| M8 | Hardening: enforcement scope, backup, retensi, unit systemd, dokumentasi akhir | Checklist keamanan lengkap, runbook ada |

Dependensi utama: M1 → M2 → M3 → (M4, M5, M6 paralel) → M7 → M8. Item 🔴 di Bagian 12 harus terjawab sebelum M3 (Q4, Q5), M4 (Q3, Q16), dan M5 (Q6).

## 15. Checklist Konsistensi Akhir

Sebelum menyatakan selesai, agent memverifikasi:

- [ ] Setiap tabel di DDL punya entri ERD dan dipakai minimal oleh satu endpoint atau proses.
- [ ] Setiap endpoint di API Spec ada di `openapi.yaml`, di Technical Design, dan punya user story di PRD.
- [ ] Nilai enum identik di DDL, state machine, Pydantic, dan UI.
- [ ] Setiap `[OPEN]` tercatat di `00-open-questions.md` dan setiap penyimpangan dari SPEC-A tercatat di `00-decision-log.md`.
- [ ] Tidak ada sisa referensi ke file flat state atau marker filesystem.
- [ ] Setiap aturan keras di `AGENTS.md` punya tes atau mekanisme penegak yang disebut di Implementation Plan.
- [ ] Laporan akhir ke pengguna memuat: dokumen yang dibuat, asumsi yang dipakai, dan pertanyaan yang masih menunggu jawaban.
