-- 003_agent_runtime.sql
-- Fondasi agent runtime (N0, F-18): provider/model, role settings, transkrip
-- agent, riwayat tool, plus snapshot konfigurasi di worker_runs.
-- Referensi: docs/03-database-schema.md §2 (DDL final) dan 06-implementation-plan.md TN0.1.
--
-- Aturan keras #6: API key TIDAK pernah ada di kolom mana pun. Hanya
-- `api_key_ref` (path file 0600 di luar DB) yang disimpan.
-- Aturan keras #7: aditif murni — tabel eksisting hanya menerima
-- `ALTER TABLE ... ADD COLUMN`. Migrasi dicatat di `schema_migrations`
-- oleh runner (controlplane/db/migrate.py), jadi tidak diulang.
BEGIN IMMEDIATE;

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
    -- tool dengan konsekuensi jaringan wajib menyebut host DAN wajib diperiksa scope.
    -- CATATAN (F-23): `in_scope IS NOT NULL` ditambahkan eksplisit karena
    -- `in_scope IN (0,1)` bernilai NULL ketika in_scope NULL, dan CHECK yang
    -- bernilai NULL LOLOS di SQLite — tanpa klausa ini scope check bisa
    -- dilewati (aturan keras #5).
    CHECK (tool_name NOT IN ('run_tool','http_request')
           OR (target_host IS NOT NULL AND in_scope IS NOT NULL AND in_scope IN (0,1)))
);
CREATE INDEX IF NOT EXISTS idx_tool_invocations_run ON tool_invocations(run_id, seq);
CREATE INDEX IF NOT EXISTS idx_tool_invocations_name ON tool_invocations(tool_name);

-- 16. Kolom additive pada worker_runs (snapshot konfigurasi saat spawn).
-- NULL berarti spawn belum punya snapshot (mis. run lama / role belum diset).
ALTER TABLE worker_runs ADD COLUMN provider_id TEXT
    REFERENCES model_providers(id) ON DELETE SET NULL;
ALTER TABLE worker_runs ADD COLUMN model_id TEXT;
ALTER TABLE worker_runs ADD COLUMN agent_config TEXT
    CHECK (agent_config IS NULL OR json_valid(agent_config));

COMMIT;
