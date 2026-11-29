# 03 — Database Schema (Final, Agent Runtime)

SSOT: satu file SQLite `control.db` (`CP_DB_PATH`, default `/srv/control/data/control.db` pada deployment host baru). PRAGMA wajib saat koneksi dibuka:

```sql
PRAGMA journal_mode = WAL;
PRAGMA busy_timeout = 5000;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;
```

Dokumen ini adalah keadaan akhir setelah migrasi `001_init.sql`, `002_add_platforms.sql`, dan `003_agent_runtime.sql`. **Aturan keras #7**: setiap perubahan skema hanya lewat file migrasi bernomor di `controlplane/db/migrations/`, dicatat di `schema_migrations`; tanpa DDL ad-hoc di runtime.

> Catatan pivot: mesin eksekusi LLM sekarang adalah **agent loop milik CP sendiri** (`controlplane/agent/`) yang memanggil API OpenAI-compatible. Tidak ada tabel, kolom, atau path milik runtime LLM lama di skema ini. Provider/API key dikelola lewat tabel baru di §5.

---

## 1. DDL final tabel inti (migrasi 001 + 002)

```sql
-- 1. Master Target Management
CREATE TABLE IF NOT EXISTS targets (
    id TEXT PRIMARY KEY,                       -- slug: ^[a-z0-9][a-z0-9-]{1,62}$
    program_name TEXT NOT NULL,
    platform TEXT NOT NULL CHECK (platform IN ('hackerone','bugcrowd','yeswehack','intigriti','vdp','independent','internal')),
    asset_type TEXT NOT NULL CHECK (asset_type IN ('web','api','mobile','cidr')),
    primary_host TEXT NOT NULL,
    in_scope_hosts TEXT NOT NULL CHECK (json_valid(in_scope_hosts)),  -- JSON array
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued','active','blocked','completed','quarantined')),
    login_required INTEGER NOT NULL DEFAULT 0 CHECK (login_required IN (0,1)),
    login_gate_note TEXT,
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    max_attempts INTEGER NOT NULL DEFAULT 3 CHECK (max_attempts > 0),
    last_attempt_at TIMESTAMP,
    quarantine_reason TEXT,
    quarantined_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    priority INTEGER NOT NULL DEFAULT 100,       -- urutan eksekusi (migrasi 007)
    CHECK (status <> 'quarantined' OR quarantine_reason IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS idx_targets_priority ON targets(priority, created_at);

-- 2. Scoped Audit Areas
CREATE TABLE IF NOT EXISTS target_areas (
    id TEXT PRIMARY KEY,                       -- "<target_id>:<scope>"
    target_id TEXT NOT NULL REFERENCES targets(id) ON DELETE CASCADE,
    scope TEXT NOT NULL,
    bug_classes TEXT NOT NULL CHECK (json_valid(bug_classes)),  -- JSON array
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending','probed','closed','blocked')),
    blocker_reason TEXT,
    verdict TEXT,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CHECK (status <> 'closed' OR verdict IS NOT NULL),
    CHECK (status <> 'blocked' OR blocker_reason IS NOT NULL)
);

-- 3. Telemetry & Event Log (append-only)
CREATE TABLE IF NOT EXISTS pipeline_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    target_id TEXT REFERENCES targets(id) ON DELETE SET NULL,
    run_id TEXT,                               -- FK lunak ke worker_runs.id
    agent_id TEXT NOT NULL,                    -- "worker", "verifier", "judge", "orchestrator", "operator:<nama>"
    event_type TEXT NOT NULL,                  -- registry: 04-api-spec §2
    severity TEXT NOT NULL DEFAULT 'info' CHECK (severity IN ('info','warn','error','critical')),
    payload TEXT NOT NULL CHECK (json_valid(payload)),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE TRIGGER IF NOT EXISTS pipeline_events_no_update
BEFORE UPDATE ON pipeline_events BEGIN
    SELECT RAISE(ABORT, 'pipeline_events is append-only');
END;
CREATE TRIGGER IF NOT EXISTS pipeline_events_no_delete
BEFORE DELETE ON pipeline_events BEGIN
    SELECT RAISE(ABORT, 'pipeline_events is append-only');
END;
CREATE INDEX IF NOT EXISTS idx_events_target_time ON pipeline_events(target_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_events_type ON pipeline_events(event_type);

-- 4. Vulnerability Findings & Submissions
CREATE TABLE IF NOT EXISTS findings (
    id TEXT PRIMARY KEY,                       -- UUID v4
    target_id TEXT NOT NULL REFERENCES targets(id) ON DELETE CASCADE,
    area_id TEXT REFERENCES target_areas(id) ON DELETE RESTRICT,
    title TEXT NOT NULL,
    bug_class TEXT NOT NULL,
    severity TEXT NOT NULL CHECK (severity IN ('low','medium','high','critical')),
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft','verifying','valid','invalid','submitted')),
    poc_markdown TEXT NOT NULL,
    raw_request_response TEXT,
    verification_proof TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    verified_at TIMESTAMP,
    CHECK (status <> 'valid'
           OR (verification_proof IS NOT NULL AND length(verification_proof) > 0
               AND raw_request_response IS NOT NULL AND length(raw_request_response) > 0
               AND verified_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS idx_findings_filter ON findings(target_id, status, bug_class);

-- 5. Human & Machine Approvals (Gates)
CREATE TABLE IF NOT EXISTS gate_approvals (
    id TEXT PRIMARY KEY,                       -- UUID v4
    target_id TEXT NOT NULL REFERENCES targets(id) ON DELETE CASCADE,
    gate_name TEXT NOT NULL,
    required_action TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected')),
    context_data TEXT CHECK (context_data IS NULL OR json_valid(context_data)),
    resolution_data TEXT CHECK (resolution_data IS NULL OR json_valid(resolution_data)),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    resolved_at TIMESTAMP,
    CHECK (status = 'pending' OR resolved_at IS NOT NULL),
    CHECK (status <> 'pending' OR resolution_data IS NULL)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_gate_pending
  ON gate_approvals(target_id, gate_name) WHERE status = 'pending';

-- 6. System Runtime State & Killswitches
CREATE TABLE IF NOT EXISTS runtime_switches (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
INSERT OR IGNORE INTO runtime_switches (key, value) VALUES
 ('scheduler_status', 'active'),
 ('kill_switch_active', '0'),
 ('drain_mode', '0');

-- 7. Worker & Verifier Runs (lihat §2 untuk kolom tambahan 003)
CREATE TABLE IF NOT EXISTS worker_runs (
    id TEXT PRIMARY KEY,                       -- UUID v4
    target_id TEXT NOT NULL REFERENCES targets(id) ON DELETE CASCADE,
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
CREATE INDEX IF NOT EXISTS idx_runs_status ON worker_runs(status);

-- 8. Auth (token mentah TIDAK pernah disimpan)
CREATE TABLE IF NOT EXISTS api_tokens (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL CHECK (role IN ('operator','worker','verifier','viewer')),
    token_hash TEXT NOT NULL UNIQUE,           -- sha256 hex
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_used_at TIMESTAMP,
    revoked_at TIMESTAMP,
    CHECK (revoked_at IS NULL OR last_used_at IS NOT NULL)
);

-- 9. Token usage per window (dashboard header)
CREATE TABLE IF NOT EXISTS usage_counters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    window_start TIMESTAMP NOT NULL,
    provider TEXT NOT NULL,
    tokens_in INTEGER NOT NULL DEFAULT 0 CHECK (tokens_in >= 0),
    tokens_out INTEGER NOT NULL DEFAULT 0 CHECK (tokens_out >= 0),
    requests INTEGER NOT NULL DEFAULT 0 CHECK (requests >= 0)
);

-- 10. Migrasi
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
```

Perubahan `001` → `002` (`002_add_platforms.sql`): rebuild tabel `targets` untuk memperluas `CHECK (platform ...)` menjadi 7 nilai (SQLite tidak bisa mengubah CHECK via `ALTER TABLE`); data dipertahankan (create `targets_new` → copy → drop → rename).

---

## 2. DDL tabel baru agent runtime (`003_agent_runtime.sql`)

```sql
-- 11. Provider model (OpenAI-compatible). API key TIDAK pernah di kolom ini.
CREATE TABLE IF NOT EXISTS model_providers (
    id TEXT PRIMARY KEY,                       -- UUID v4
    name TEXT NOT NULL UNIQUE,                 -- label dashboard, mis. "9router-vps"
    base_url TEXT NOT NULL,                    -- mis. "http://127.0.0.1:20128/v1" (tanpa trailing slash)
    api_key_ref TEXT NOT NULL,                 -- path file 0600 DI LUAR DB; bukan nilai key
    api_mode TEXT NOT NULL DEFAULT 'chat_completions'
        CHECK (api_mode IN ('chat_completions','responses')),
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CHECK (length(base_url) > 0),
    CHECK (length(api_key_ref) > 0)
);
CREATE INDEX IF NOT EXISTS idx_providers_enabled ON model_providers(enabled);

-- 12. Cache daftar model dari GET {base_url}/models
CREATE TABLE IF NOT EXISTS model_catalog (
    provider_id TEXT NOT NULL REFERENCES model_providers(id) ON DELETE CASCADE,
    model_id TEXT NOT NULL,
    context_length INTEGER CHECK (context_length IS NULL OR context_length > 0),
    fetched_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (provider_id, model_id)
);
CREATE INDEX IF NOT EXISTS idx_catalog_model ON model_catalog(model_id);

-- 13. Pemilihan model per peran (snapshot ke worker_runs saat spawn)
CREATE TABLE IF NOT EXISTS role_settings (
    role TEXT PRIMARY KEY CHECK (role IN ('worker','verifier','judge','triage')),
    provider_id TEXT NOT NULL REFERENCES model_providers(id) ON DELETE RESTRICT,
    model_id TEXT NOT NULL,
    temperature REAL NOT NULL DEFAULT 0.2 CHECK (temperature >= 0 AND temperature <= 2),
    max_steps INTEGER NOT NULL DEFAULT 60 CHECK (max_steps > 0),
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 14. Transkrip agent (append-only per run; sumber kontrol penuh di SPA)
CREATE TABLE IF NOT EXISTS agent_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES worker_runs(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL CHECK (seq >= 0),
    role TEXT NOT NULL CHECK (role IN ('system','user','assistant','tool')),
    content TEXT,
    tool_calls TEXT CHECK (tool_calls IS NULL OR json_valid(tool_calls)),
    tool_call_id TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (run_id, seq),
    CHECK (content IS NOT NULL OR tool_calls IS NOT NULL),
    CHECK (role <> 'tool' OR tool_call_id IS NOT NULL),
    CHECK (role = 'assistant' OR tool_calls IS NULL)
);
CREATE INDEX IF NOT EXISTS idx_agent_messages_run ON agent_messages(run_id, seq);

-- 15. Riwayat eksekusi tool (audit + bahan UI "tool calls")
CREATE TABLE IF NOT EXISTS tool_invocations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES worker_runs(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL CHECK (seq >= 0),
    tool_name TEXT NOT NULL
        CHECK (tool_name IN ('run_tool','http_request','list_areas','report_area',
                             'report_finding','request_gate','heartbeat','finish')),
    args TEXT NOT NULL CHECK (json_valid(args)),
    target_host TEXT,                          -- host/URL sasaran; NULL untuk tool non-jaringan
    in_scope INTEGER CHECK (in_scope IS NULL OR in_scope IN (0,1)),
                                               -- NULL = tool tidak butuh scope check;
                                               -- 1 = diperiksa & in-scope; 0 = pelanggaran (tidak dieksekusi)
    exit_code INTEGER,
    output_excerpt TEXT,                       -- dipotong (maks 8 KiB) dan diredaksi
    duration_ms INTEGER CHECK (duration_ms IS NULL OR duration_ms >= 0),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (run_id, seq),
    -- bukti DB: tool di luar scope TIDAK PERNAH dieksekusi (tanpa exit code)
    CHECK (in_scope IS NULL OR in_scope = 1 OR exit_code IS NULL),
    -- tool dengan konsekuensi jaringan wajib menyebut host DAN wajib diperiksa scope
    CHECK (tool_name NOT IN ('run_tool','http_request')
           OR (target_host IS NOT NULL AND in_scope IN (0,1)))
);
CREATE INDEX IF NOT EXISTS idx_tool_invocations_run ON tool_invocations(run_id, seq);
CREATE INDEX IF NOT EXISTS idx_tool_invocations_name ON tool_invocations(tool_name);

-- 16. Kolom additive pada worker_runs (snapshot konfigurasi saat spawn)
ALTER TABLE worker_runs ADD COLUMN provider_id TEXT
    REFERENCES model_providers(id) ON DELETE SET NULL;
ALTER TABLE worker_runs ADD COLUMN model_id TEXT;
ALTER TABLE worker_runs ADD COLUMN agent_config TEXT
    CHECK (agent_config IS NULL OR json_valid(agent_config));
```

Isi `agent_config` (snapshot, ditulis orchestrator saat spawn; **tanpa** `api_key_ref` dan tanpa key):

```json
{ "provider_name": "9router-vps", "base_url": "http://127.0.0.1:20128/v1",
  "api_mode": "chat_completions", "model_id": "boz/qwen-4-max",
  "temperature": 0.2, "max_steps": 60, "prompt_version": "v1", "mode": "worker" }
```

Konsekuensi yang ditegakkan skema:

- `DELETE /api/providers/{id}` saat provider masih dipakai `role_settings` gagal di level FK (`ON DELETE RESTRICT`) → API memetakan ke **409**.
- Perubahan `role_settings` hanya memengaruhi run berikutnya; run berjalan membaca `worker_runs.provider_id/model_id/agent_config`.
- Nama tool di `tool_invocations` adalah enum; menambah tool baru = migrasi bernomor baru + baris registry.

---

## 3. ERD (Mermaid)

```mermaid
erDiagram
    targets ||--o{ target_areas : "has (CASCADE)"
    targets ||--o{ pipeline_events : "emits (SET NULL)"
    targets ||--o{ findings : "has (CASCADE)"
    targets ||--o{ gate_approvals : "blocks (CASCADE)"
    targets ||--o{ worker_runs : "runs (CASCADE)"
    target_areas ||--o{ findings : "area (RESTRICT)"
    worker_runs ||--o{ pipeline_events : "run_id (soft)"
    worker_runs ||--o{ agent_messages : "transcript (CASCADE)"
    worker_runs ||--o{ tool_invocations : "tool log (CASCADE)"
    model_providers ||--o{ model_catalog : "catalog (CASCADE)"
    model_providers ||--o{ role_settings : "role default (RESTRICT)"
    model_providers ||--o{ worker_runs : "snapshot (SET NULL)"
```

Tabel nilai enum:

| Kolom | Nilai |
| --- | --- |
| `targets.platform` | `hackerone`, `bugcrowd`, `yeswehack`, `intigriti`, `vdp`, `independent`, `internal` |
| `targets.asset_type` | `web`, `api`, `mobile`, `cidr` |
| `targets.status` | `queued`, `active`, `blocked`, `completed`, `quarantined` |
| `target_areas.status` | `pending`, `probed`, `closed`, `blocked` |
| `findings.status` | `draft`, `verifying`, `valid`, `invalid`, `submitted` |
| `findings.severity` | `low`, `medium`, `high`, `critical` |
| `gate_approvals.status` | `pending`, `approved`, `rejected` |
| `pipeline_events.severity` | `info`, `warn`, `error`, `critical` |
| `worker_runs.role` | `worker`, `verifier` (judge berjalan sebagai run `verifier` dengan `agent_config.mode="judge"`) |
| `worker_runs.status` | `running`, `succeeded`, `failed`, `timeout`, `killed`, `orphaned` |
| `api_tokens.role` | `operator`, `worker`, `verifier`, `viewer` |
| `model_providers.api_mode` | `chat_completions` (default), `responses` (opsional) |
| `role_settings.role` | `worker`, `verifier`, `judge`, `triage` |
| `agent_messages.role` | `system`, `user`, `assistant`, `tool` |
| `tool_invocations.tool_name` | `run_tool`, `http_request`, `list_areas`, `report_area`, `report_finding`, `request_gate`, `heartbeat`, `finish` |

---

## 4. Aturan integritas yang diberlakukan DB (bukan hanya aplikasi)

Invarian lama (tetap berlaku):

- Semua enum via `CHECK`; semua kolom JSON via `CHECK (json_valid(...))`.
- `pipeline_events` append-only via trigger `RAISE(ABORT)` (aturan keras #8).
- `findings.status='valid'` mustahil tanpa `verification_proof` + `raw_request_response` + `verified_at` (aturan keras #4).
- `target_areas.status='closed'` mustahil tanpa `verdict`; `='blocked'` tanpa `blocker_reason`.
- Satu gate pending per `(target_id, gate_name)` via partial unique index `uq_gate_pending`.
- `targets.status='quarantined'` mustahil tanpa `quarantine_reason`.

Invarian baru agent runtime:

- **Tidak ada API key di DB.** Satu-satunya kolom yang menyentuh rahasia adalah `model_providers.api_key_ref`, yaitu *path* file `0600` di luar DB (aturan keras #6). Tidak ada kolom `api_key`, dan key tidak pernah masuk `pipeline_events.payload` maupun log.
- `agent_messages (run_id, seq)` unik → transkrip tidak bisa ditimpa/diduplikasi; `tool_calls` wajib JSON valid; `role='tool'` wajib punya `tool_call_id`; hanya `assistant` yang boleh membawa `tool_calls`.
- `tool_invocations`: `in_scope=0` **tidak boleh** punya `exit_code` — bukti struktural bahwa tool di luar scope tidak pernah dijalankan (aturan keras #5). `run_tool`/`http_request` wajib punya `target_host` dan `in_scope ∈ {0,1}` (scope check tidak boleh dilewati). Tool non-jaringan memakai `in_scope IS NULL` (tidak relevan untuk scope).
- `role_settings.provider_id` memakai `ON DELETE RESTRICT` → provider yang masih dipakai tidak bisa dihapus (409 di API).
- Snapshot konfigurasi (`worker_runs.provider_id`, `model_id`, `agent_config`) membekukan konfigurasi per run: mengubah `role_settings` di tengah run tidak mengubah run itu.

---

## 5. Migrasi

- File SQL bernomor `controlplane/db/migrations/NNN_<nama>.sql`, dicatat di `schema_migrations`, dijalankan lewat `python -m controlplane.cli migrate`.
- Migrasi hanya **additive** (tabel/kolom/index baru; `ALTER TABLE ... ADD COLUMN` dengan default). Perubahan merusak = versi DB baru + export.
- Idempoten: `INSERT OR IGNORE INTO schema_migrations` setelah eksekusi berhasil dalam satu transaksi.

| Versi | File | Isi |
| --- | --- | --- |
| 1 | `001_init.sql` | DDL §1 tabel 1–10 |
| 2 | `002_add_platforms.sql` | rebuild `targets` untuk 7 platform (D-20) |
| 3 | `003_agent_runtime.sql` | tabel 11–15 + 3 kolom additive `worker_runs` (§2) |
| 4 | `004_verifier_tools.sql` | pendukung verifier (tanpa tabel baru) |
| 5 | `005_finding_dedup.sql` | kolom additive `findings.dedup_key` |
| 6 | `006_target_discovery.sql` | `candidate_targets`, `discovery_runs` |
| 7 | `007_target_management.sql` | `targets.priority` + index; `discovery_runs.provider_id/model_id/platform` |
| 8 | `008_discovery_prompts.sql` | `discovery_prompts` (template universal + blok kategori, unique partial index per kategori) + seed universal (N17, F-39) |
| 9 | `009_operator_auth.sql` | `operator_users` (username UNIQUE, password_hash pbkdf2), `failed_logins` (rate-limit login) + index (N18, F-38) |
| 10 | `010_finding_status_category.sql` | rebuild `findings`: kolom `category` (valid/invalid/staging) + status diperluas (accepted/duplicate/out_of_scope) (N20, F-41) |
| 11 | `011_role_context_compact.sql` | `role_settings.context_compact_ratio` (fraksi context window untuk auto-compact) (N21, F-42) |

---

## 6. Retensi & backup

- `pipeline_events` dipangkas setelah 30 hari, kecuali `severity IN ('error','critical')`.
- `usage_counters` dipangkas setelah 90 hari.
- `agent_messages` + `tool_invocations` ikut siklus hidup run; pemangkasan transkrip run lebih tua dari 30 hari diperbolehkan (kecuali run yang memiliki finding `valid`/`submitted` — bukti verifikasi tidak boleh hilang).
- Backup harian `sqlite3 control.db ".backup 'control-YYYYMMDD.db'"`, retensi 14 salinan.
- `api_key_ref` menunjuk file di `CP_SECRETS_DIR` (default `/srv/control/secrets`, `chmod 0600`); file **tidak** ikut backup DB dan tidak pernah disalin ke repo/dokumen.
- Prune jalan via `cli` + timer systemd, bukan manual.
