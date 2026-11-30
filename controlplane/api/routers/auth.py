"""Router auth operator: login password + ganti password + me (N18).

Semantik yang ditegakkan:
- `POST /api/auth/login` publik (di-exempt middleware): kredensial ditukar
  session token `api_tokens` role operator. Token mentah hanya di respons ini
  sekali; hash sha256 tersimpan (aturan keras #6).
- Password salah / user tidak ada -> 401 `invalid_credentials` dengan PESAN
  SAMA untuk keduanya (jangan bocorkan field mana yang salah).
- Rate-limit sederhana: >= 5 gagal dalam 15 menit per username -> 429
  `too_many_attempts`, event severity `warn`. Sukses menghapus counter.
- `POST /api/auth/password` wajib token operator valid: ganti password.
  Token lama TIDAK dicabut (keputusan tercatat: token tetap valid sampai
  operator logout/manual).
- `GET /api/auth/me` token valid -> name/role dari token row middleware.
"""

from __future__ import annotations

import sqlite3
import uuid

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from controlplane.api import auth
from controlplane.api.errors import APIError
from controlplane.api.passwords import hash_password, verify_password
from controlplane.db.conn import get_conn, now_utc
from controlplane.db.queries import insert_event

router = APIRouter()

FAILED_LOGIN_LIMIT = 5
FAILED_LOGIN_WINDOW_MINUTES = 15
MIN_PASSWORD_LENGTH = 8


class LoginIn(BaseModel):
    username: str = Field(min_length=1)
    password: str = Field(min_length=1)


class PasswordChangeIn(BaseModel):
    old_password: str = Field(min_length=1)
    new_password: str = Field(min_length=1)


def _db() -> sqlite3.Connection:
    return get_conn()


def _failed_login_count(con: sqlite3.Connection, username: str) -> int:
    row = con.execute(
        "SELECT COUNT(*) FROM failed_logins"
        " WHERE username = ? AND at >= datetime('now', ?)",
        (username, f"-{FAILED_LOGIN_WINDOW_MINUTES} minutes"),
    ).fetchone()
    return int(row[0])


@router.post("/api/auth/login", tags=["auth"])
def login(body: LoginIn):
    con = _db()
    if _failed_login_count(con, body.username) >= FAILED_LOGIN_LIMIT:
        insert_event(
            con, agent_id=f"login:{body.username}", event_type="settings.changed",
            severity="warn", payload={"action": "login_rate_limited"},
        )
        con.commit()
        raise APIError(429, "too_many_attempts",
                       "terlalu banyak percobaan gagal; coba lagi nanti")

    row = con.execute("SELECT * FROM operator_users WHERE username = ?",
                      (body.username,)).fetchone()
    ok = row is not None and verify_password(body.password, row["password_hash"])
    if not ok:
        con.execute("INSERT INTO failed_logins (username, at) VALUES (?, ?)",
                    (body.username, now_utc()))
        con.commit()
        # Pesan SAMA untuk password salah dan user tidak ada (jangan bocorkan field).
        raise APIError(401, "invalid_credentials", "username atau password salah")

    # `api_tokens.name` UNIQUE: satu nama per token. Login berulang memakai
    # nama `login:<user>#<uuid>` supaya tidak bentrok; token login lama dengan
    # nama lama dicabut agar tabel tidak menumpuk (satu sesi login aktif).
    con.execute(
        "UPDATE api_tokens SET revoked_at = ?, last_used_at = COALESCE(last_used_at, ?)"
        " WHERE name LIKE ? AND revoked_at IS NULL",
        (now_utc(), now_utc(), f"login:{body.username}%"),
    )
    token, token_row = auth.create_token(
        name=f"login:{body.username}#{uuid.uuid4().hex[:12]}", role="operator")
    con.execute("DELETE FROM failed_logins WHERE username = ?", (body.username,))
    insert_event(
        con, agent_id=auth.token_name(token_row), event_type="settings.changed",
        severity="info", payload={"action": "login", "username": body.username},
    )
    con.commit()
    return {"token": token, "name": token_row["name"], "role": token_row["role"]}


@router.post("/api/auth/password", tags=["auth"])
def change_password(request: Request, body: PasswordChangeIn):
    operator = auth.require_role(request.state.token_row, auth.OPERATOR)
    if len(body.new_password) < MIN_PASSWORD_LENGTH:
        raise APIError(422, "weak_password",
                       f"password baru minimal {MIN_PASSWORD_LENGTH} karakter")

    con = _db()
    # Pemilik kredensial: token hasil login bernama `login:<username>`; token
    # operator manual (CLI) tidak punya pemetaan — pakai satu-satunya user,
    # tolak ambigu (single-operator deployment, sesuai lingkup N18).
    name = operator["name"]
    if name.startswith("login:"):
        row = con.execute("SELECT * FROM operator_users WHERE username = ?",
                          (name[len("login:"):].split("#", 1)[0],)).fetchone()
    else:
        rows = con.execute("SELECT * FROM operator_users").fetchall()
        row = rows[0] if len(rows) == 1 else None
    if row is None or not verify_password(body.old_password, row["password_hash"]):
        raise APIError(403, "wrong_old_password", "password lama salah")

    con.execute("UPDATE operator_users SET password_hash = ?, updated_at = ?"
                " WHERE id = ?", (hash_password(body.new_password), now_utc(), row["id"]))
    insert_event(
        con, agent_id=auth.token_name(operator), event_type="settings.changed",
        severity="info", payload={"action": "password_changed"},
    )
    con.commit()
    # Token lama TIDAK dicabut: tetap valid sampai operator logout/manual.
    return {"ok": True}


@router.get("/api/auth/me", tags=["auth"])
def me(request: Request):
    token_row = auth.require_role(request.state.token_row, auth.READ)
    return {"name": token_row["name"], "role": token_row["role"]}
