-- 011_role_context_compact.sql
-- N21: auto-compact konteks per role, skala relatif terhadap context window
-- model yang TERDETEKSI saat test provider (model_catalog.context_length).
--
-- `context_compact_ratio` = fraksi context window tempat auto-compact mulai
-- memangkas riwayat (0.1..1.0). Nilai absolut token dihitung saat run:
--   limit = model_catalog.context_length * context_compact_ratio
-- Model tanpa context_length -> pakai fallback CP_CONTEXT_TOKEN_LIMIT.
-- Migrasi additive-friendly: ALTER ADD COLUMN dengan default (bukan rebuild).
BEGIN IMMEDIATE;

ALTER TABLE role_settings ADD COLUMN context_compact_ratio REAL NOT NULL DEFAULT 0.8
    CHECK (context_compact_ratio > 0 AND context_compact_ratio <= 1);

COMMIT;
