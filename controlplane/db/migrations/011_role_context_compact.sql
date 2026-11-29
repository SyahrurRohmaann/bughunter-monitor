-- 011_role_context_compact.sql
-- N21: auto-compact konteks per role, skala relatif terhadap context window
-- model yang TERDETEKSI saat test provider (model_catalog.context_length).
--
-- `context_compact_ratio` = fraksi context window tempat auto-compact mulai
-- memangkas riwayat (0.1..1.0). Limit absolut token dihitung saat run:
--   limit = model_catalog.context_length * context_compact_ratio
-- Model tanpa context_length -> pakai fallback CP_CONTEXT_TOKEN_LIMIT.
--
-- CATATAN: beberapa build SQLite menolak `ADD COLUMN ... NOT NULL DEFAULT` pada
-- tabel yang sudah berisi baris (kuirk optimizer untuk DEFAULT non-konstan).
-- Karena itu kolom ditambah NULL-able, lalu diisi nilai default untuk baris
-- lama. Batas 0.1..1.0 ditegakkan oleh Pydantic (RoleSettingIn) di API;
-- CHECK kolom tidak dipasang agar ALTER kompatibel semua build.
BEGIN IMMEDIATE;

ALTER TABLE role_settings ADD COLUMN context_compact_ratio REAL;
UPDATE role_settings SET context_compact_ratio = 0.8 WHERE context_compact_ratio IS NULL;

COMMIT;
