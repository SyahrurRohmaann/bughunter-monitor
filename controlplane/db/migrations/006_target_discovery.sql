-- 006_target_discovery.sql
-- Pipeline discovery kandidat target (3 state: new -> candidate -> ready),
-- probe_state terpisah (unprobed/probing/probe_failed/probed), intel policy
-- dengan TTL (intel_expires_at). Kandidat TIDAK PERNAH masuk tabel targets
-- sebelum operator import (aturan keras #3/#7: state lewat machine, aditif).
-- Referensi desain: percakapan migrasi target-refill (joni) -> SQLite.
BEGIN IMMEDIATE;

-- 17. Kandidat target hasil discovery
CREATE TABLE IF NOT EXISTS candidate_targets (
    id TEXT PRIMARY KEY,                       -- slug canonical (lowercase alnum)
    slug_suffix TEXT,                          -- suffix Bugcrowd asli (-mbb-og dll)
    platform TEXT NOT NULL
        CHECK (platform IN ('hackerone','bugcrowd','yeswehack','intigriti','vdp',
                            'independent','internal')),
    name TEXT,
    program_type TEXT CHECK (program_type IS NULL OR
                             program_type IN ('bug bounty','vdp')),
    asset_type TEXT CHECK (asset_type IS NULL OR
                           asset_type IN ('web','api','mobile','cidr','binary')),
    primary_host TEXT,
    in_scope_hosts TEXT CHECK (in_scope_hosts IS NULL OR json_valid(in_scope_hosts)),
    scope_items TEXT CHECK (scope_items IS NULL OR json_valid(scope_items)),
    scope_fetched_at TIMESTAMP,

    -- intel kelayakan (dari sumber feed, murah)
    max_payout REAL,
    age_days INTEGER,
    rewarded_vulns INTEGER,
    avg_payout REAL,
    login_gate TEXT CHECK (login_gate IS NULL OR
                           login_gate IN ('unknown','accept','accept_manual','reject')),
    signup_url TEXT,

    -- intel policy (mahal: fetch halaman program live, hanya top-N)
    intel_policy_md TEXT,
    intel_out_of_scope TEXT CHECK (intel_out_of_scope IS NULL OR
                                   json_valid(intel_out_of_scope)),
    intel_fetched_at TIMESTAMP,
    intel_expires_at TIMESTAMP,                -- TTL 7 hari (RULES_MAX_AGE_S joni)

    -- state machine (koreksi review: unprobed DILARANG pool; probe_failed
    -- tetap eligible di tier bawah; stale intel boleh import dengan refetch)
    state TEXT NOT NULL DEFAULT 'new'
        CHECK (state IN ('new','candidate','ready','imported','rejected','expired')),
    probe_state TEXT NOT NULL DEFAULT 'unprobed'
        CHECK (probe_state IN ('unprobed','probing','probe_failed','probed')),
    intel_state TEXT NOT NULL DEFAULT 'none'
        CHECK (intel_state IN ('none','fetching','fresh','stale')),

    -- feedback loop fase 2 (column ada, belum dipakai ranking v1)
    submitted_count INTEGER NOT NULL DEFAULT 0 CHECK (submitted_count >= 0),
    valid_count INTEGER NOT NULL DEFAULT 0 CHECK (valid_count >= 0),

    source TEXT,                               -- bountyindex|bounty-targets-data|security-research-library|manual
    last_run_id TEXT REFERENCES discovery_runs(id) ON DELETE SET NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_candidate_pool ON candidate_targets(state, probe_state);
CREATE INDEX IF NOT EXISTS idx_candidate_intel ON candidate_targets(intel_state, intel_expires_at);

-- 18. Ringkasan run discovery (audit trail: apa yang di-skip dan kenapa)
CREATE TABLE IF NOT EXISTS discovery_runs (
    id TEXT PRIMARY KEY,                       -- UUID v4
    started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    finished_at TIMESTAMP,
    sources_ok INTEGER NOT NULL DEFAULT 0 CHECK (sources_ok >= 0),
    added INTEGER NOT NULL DEFAULT 0 CHECK (added >= 0),
    skipped TEXT CHECK (skipped IS NULL OR json_valid(skipped)),
    -- skipped: [{"slug": "...", "gate": "dedupe|blocked_host|opaque|dead_slug|saturated|login_gate", "reason": "..."}]
    error TEXT
);

-- 19. Event discovery masuk pipeline_events (append-only, trigger sudah ada
--     di 001): event_type "discovery.*" dicatat dari kode, bukan trigger baru.

COMMIT;
