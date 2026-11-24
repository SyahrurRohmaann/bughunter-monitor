-- 002_add_platforms.sql
-- Perluasan multi-platform targets.platform (D-20): tambah yeswehack, intigriti, independent.
-- SQLite tidak dapat mengubah CHECK eksisting via ALTER TABLE; rebuild tabel dengan data preservation.
-- Referensi: docs/03-database-schema.md §1 (DDL final) dan §4 (migrasi).
PRAGMA foreign_keys = OFF;
BEGIN IMMEDIATE;

CREATE TABLE targets_new (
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

INSERT INTO targets_new
    (id, program_name, platform, asset_type, primary_host, in_scope_hosts, status,
     login_required, login_gate_note, attempt_count, max_attempts, last_attempt_at,
     quarantine_reason, quarantined_at, created_at, updated_at)
SELECT id, program_name, platform, asset_type, primary_host, in_scope_hosts, status,
       login_required, login_gate_note, attempt_count, max_attempts, last_attempt_at,
       quarantine_reason, quarantined_at, created_at, updated_at
FROM targets;

DROP TABLE targets;
ALTER TABLE targets_new RENAME TO targets;

INSERT OR IGNORE INTO schema_migrations (version) VALUES (2);
COMMIT;

PRAGMA foreign_keys = ON;
