"""Auth: token sha256 + matriks peran (T2.1, T2.2).

- Token mentah TIDAK pernah disimpan; hanya sha256 hex di `api_tokens.token_hash`.
- Token ditampilkan sekali saat `cli token create`.
- Matriks peran: operator mencakup viewer; worker/verifier sesuai endpoint.
- Aturan keras #6: rahasia tidak pernah di log.
"""

import hashlib
import hmac
import secrets
import sqlite3
import uuid

from controlplane.db.conn import get_conn, now_utc

ROLES = ("operator", "worker", "verifier", "viewer")


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_token(name: str, role: str) -> tuple[str, dict]:
    """Buat token baru. Return (token_mentah, row_api_tokens). Token tampil sekali."""
    if role not in ROLES:
        raise ValueError(f"role tidak valid: {role}")
    token = secrets.token_urlsafe(32)
    token_hash = hash_token(token)
    con = get_conn()
    row_id = str(uuid.uuid4())
    try:
        con.execute(
            "INSERT INTO api_tokens (id, name, role, token_hash) VALUES (?, ?, ?, ?)",
            (row_id, name, role, token_hash),
        )
        con.commit()
    except Exception:
        con.rollback()
        raise
    row = con.execute("SELECT * FROM api_tokens WHERE id = ?", (row_id,)).fetchone()
    return token, dict(row)


def authenticate(token: str | None) -> dict | None:
    """Cari token aktif (belum dicabut). Update last_used_at best-effort."""
    if not token:
        return None
    con = get_conn()
    row = con.execute(
        "SELECT * FROM api_tokens WHERE token_hash = ? AND revoked_at IS NULL",
        (hash_token(token),),
    ).fetchone()
    if row is None:
        return None
    try:
        con.execute("UPDATE api_tokens SET last_used_at = ? WHERE id = ?", (now_utc(), row["id"]))
        con.commit()
    except sqlite3.Error:
        con.rollback()
    return dict(row)


def revoke_token(token_id: str) -> bool:
    """Cabut token. Wajib last_used_at sudah terisi (CHECK DB)."""
    con = get_conn()
    con.execute("UPDATE api_tokens SET last_used_at = ?, revoked_at = ? WHERE id = ?",
                (now_utc(), now_utc(), token_id))
    con.commit()
    return con.execute("SELECT changes()").fetchone()[0] > 0


def token_name(row: dict) -> str:
    """agent_id audit untuk aksi operator = operator:<nama token> (ADD 8.1)."""
    return f"operator:{row['name']}"


class RoleError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message


def require_role(token_row: dict | None, allowed: set[str]) -> dict:
    """401 tanpa token, 403 role salah. Return row bila lolos."""
    if token_row is None:
        raise RoleError("unauthorized", "token tidak ada atau tidak valid")
    if token_row["role"] not in allowed:
        raise RoleError("forbidden", f"role '{token_row['role']}' tidak cukup; butuh {sorted(allowed)}")
    return token_row


# Matriks peran (04-api-spec.md §1): semua peran dapat membaca kecuali dinyatakan lain.
READ = {"operator", "worker", "verifier", "viewer"}
OPERATOR = {"operator"}
WORKER = {"worker"}
VERIFIER = {"verifier", "operator"}
