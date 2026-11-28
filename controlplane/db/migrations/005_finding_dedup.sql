-- 005_finding_dedup.sql
-- Dedup finding: model cenderung melaporkan bug sama berulang (judul beda,
-- isu sama). Fingerprint (target_id, bug_class, dedup_key) wajib unik;
-- ingest duplikat ditolak API (409), bukan diam-diam dobel row.
--
-- Aturan keras #7: migrasi bernomor, dicatat di schema_migrations.
BEGIN IMMEDIATE;

ALTER TABLE findings ADD COLUMN dedup_key TEXT;

CREATE INDEX IF NOT EXISTS idx_findings_dedup ON findings(target_id, bug_class, dedup_key);

COMMIT;
