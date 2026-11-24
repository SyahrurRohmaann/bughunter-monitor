-- 001_init.sql — baseline DDL final (docs/03-database-schema.md §1).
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
    CHECK (status <> 'quarantined' OR quarantine_reason IS NOT NULL)
);

-- 2. Scoped Audit Areas (menggantikan areas.json)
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

-- 3. Telemetry & Event Log (append-only; menggantikan state.json)
CREATE TABLE IF NOT EXISTS pipeline_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    target_id TEXT REFERENCES targets(id) ON DELETE SET NULL,
    run_id TEXT,                               -- FK lunak ke worker_runs.id
    agent_id TEXT NOT NULL,                    -- "worker1", "supervisor", "verifier", "operator:<nama>"
    event_type TEXT NOT NULL,                  -- registry: ADD-v1.1 8.4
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
    gate_name TEXT NOT NULL,                   -- "registration_captcha", "exploit_verification", "scope_expansion"
    required_action TEXT NOT NULL,             -- "manual_token_input", "approve_scope", "confirm_poc"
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

-- 7. Worker & Verifier Runs (sumber /healthz, liveness, recovery)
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

-- 9. Rate limit / token usage untuk header dashboard (sumber: --usage-file, D-11)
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

INSERT OR IGNORE INTO schema_migrations (version) VALUES (1);
