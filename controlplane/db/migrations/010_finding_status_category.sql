-- 010_finding_status_category.sql
-- N20: pisahkan KATEGORI (golongan validitas) dari STATUS (siklus hidup laporan)
-- pada findings, dan perluas status siklus hidup agar operator bisa menandai
-- Accepted/Duplicate/Out of scope tanpa mengubah kategori.
--
-- SQLite tidak bisa mengubah CHECK constraint lewat ALTER; rebuild tabel
-- (create/copy/drop/rename) adalah satu-satunya jalan. Migrasi ini ADDITIVE
-- dari sisi kontrak (kolom baru + nilai enum baru), bukan penghapusan data.
BEGIN IMMEDIATE;

CREATE TABLE findings_new (
    id TEXT PRIMARY KEY,
    target_id TEXT NOT NULL REFERENCES targets(id) ON DELETE CASCADE,
    area_id TEXT REFERENCES target_areas(id) ON DELETE RESTRICT,
    title TEXT NOT NULL,
    bug_class TEXT NOT NULL,
    severity TEXT NOT NULL CHECK (severity IN ('low','medium','high','critical')),
    category TEXT NOT NULL DEFAULT 'staging'
        CHECK (category IN ('valid','invalid','staging')),
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft','verifying','valid','invalid','submitted',
                          'accepted','duplicate','out_of_scope')),
    poc_markdown TEXT NOT NULL,
    raw_request_response TEXT,
    verification_proof TEXT,
    dedup_key TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    verified_at TIMESTAMP,
    CHECK (status <> 'valid'
           OR (verification_proof IS NOT NULL AND length(verification_proof) > 0
               AND raw_request_response IS NOT NULL AND length(raw_request_response) > 0
               AND verified_at IS NOT NULL))
);

INSERT INTO findings_new (id, target_id, area_id, title, bug_class, severity,
                          category, status, poc_markdown, raw_request_response,
                          verification_proof, dedup_key, created_at, verified_at)
SELECT id, target_id, area_id, title, bug_class, severity,
       CASE WHEN status IN ('valid','submitted','accepted') THEN 'valid'
            WHEN status = 'invalid' THEN 'invalid'
            ELSE 'staging' END,
       status, poc_markdown, raw_request_response, verification_proof,
       dedup_key, created_at, verified_at
FROM findings;

DROP TABLE findings;
ALTER TABLE findings_new RENAME TO findings;

CREATE INDEX IF NOT EXISTS idx_findings_filter ON findings(target_id, status, bug_class);
CREATE INDEX IF NOT EXISTS idx_findings_category ON findings(category);
CREATE INDEX IF NOT EXISTS idx_findings_dedup ON findings(target_id, bug_class, dedup_key);

COMMIT;
