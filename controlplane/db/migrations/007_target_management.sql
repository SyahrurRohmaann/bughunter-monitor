-- 007_target_management.sql
-- Manajemen target lanjutan (permintaan operator 2026-11-29):
--   (a) priority urutan eksekusi target (persisten, bukan hanya tampilan UI)
--   (b) jejak model/provider/platform pada discovery_runs (audit wizard)
--   (c) kolom pendukung filter platform pada candidate_targets sudah ada (006)
-- aturan keras #7: additive via ALTER TABLE, dicatat schema_migrations.
BEGIN IMMEDIATE;

-- 20. Urutan eksekusi target. DEFAULT 100 menjaga target lama netral;
--     ORDER BY priority ASC, created_at ASC dipakai orchestrator saat claim.
ALTER TABLE targets ADD COLUMN priority INTEGER NOT NULL DEFAULT 100;
CREATE INDEX IF NOT EXISTS idx_targets_priority ON targets(priority, created_at);

-- 21. Jejak pilihan wizard discovery. Kolom nullable: run lama tetap valid.
--     model_id DIVALIDASI terhadap model_catalog(provider_id, model_id) di API.
ALTER TABLE discovery_runs ADD COLUMN provider_id TEXT;
ALTER TABLE discovery_runs ADD COLUMN model_id TEXT;
ALTER TABLE discovery_runs ADD COLUMN platform TEXT;

COMMIT;
