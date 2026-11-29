-- 009_operator_auth.sql
-- N18: login password operator (pengganti panel token SPA).
-- - operator_users: kredensial operator. password_hash memakai format
--   pbkdf2_sha256$<iterasi>$<salt_hex>$<hash_hex> (controlplane/api/passwords.py);
--   plaintext TIDAK PERNAH disimpan (aturan keras #6).
-- - failed_logins: counter rate-limit login sederhana (>=5 gagal / 15 menit
--   per username -> 429). Tanpa FK: baris untuk username yang belum punya
--   akun tetap tercatat agar user tidak ada tidak bisa dibedakan lewat timing.
BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS operator_users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS failed_logins (
    username TEXT NOT NULL,
    at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_failed_logins_username
    ON failed_logins(username, at);

COMMIT;
