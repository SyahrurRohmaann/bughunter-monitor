"""Tes N18: login password operator (pengganti panel token).

Cover: passwords (hash/verify/salt/format rusak), login API (sukses/401
pesan sama/429 rate-limit/reset counter), ganti password (403/422/sukses),
/me, CLI set-password via subprocess, dan anti-bocor plaintext (aturan
keras #6).
"""

from __future__ import annotations

import json
import logging
import os
import pathlib
import sqlite3
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

import controlplane.db.conn as conn_mod
from controlplane.api import auth
from controlplane.api.passwords import hash_password, verify_password
from controlplane.db import migrate as migrate_mod
from controlplane.db.seed import seed_switches

PASSWORD = "rahasia-uji-123"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """DB fresh + seed; TestClient seperti pola test_providers_api.py."""
    db_path = tmp_path / "control_n18.db"
    secrets_dir = tmp_path / "secrets"
    monkeypatch.setattr(conn_mod, "DB_PATH", str(db_path))
    monkeypatch.setenv("CP_SECRETS_DIR", str(secrets_dir))
    conn_mod._local.con = None
    migrate_mod.migrate()
    seed_switches()
    from controlplane.api.main import create_app
    client = TestClient(create_app())
    return {"client": client, "tmp": tmp_path, "db_path": db_path,
            "con": conn_mod.get_conn()}


def _create_user(env, username="operator", password=PASSWORD):
    import uuid

    from controlplane.db.conn import now_utc
    env["con"].execute(
        "INSERT INTO operator_users (id, username, password_hash, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (str(uuid.uuid4()), username, hash_password(password), now_utc(), now_utc()),
    )
    env["con"].commit()


def _login(env, username="operator", password=PASSWORD):
    return env["client"].post("/api/auth/login", json={"username": username, "password": password})


def _op_headers(env):
    token, _row = auth.create_token("op-n18", "operator")
    return {"Authorization": f"Bearer {token}"}


# --- passwords.py: fungsi murni -------------------------------------------------

def test_hash_tidak_mengandung_plaintext():
    stored = hash_password(PASSWORD)
    assert PASSWORD not in stored
    assert stored.startswith("pbkdf2_sha256$")


def test_verify_password_benar_dan_salah():
    stored = hash_password(PASSWORD)
    assert verify_password(PASSWORD, stored) is True
    assert verify_password("salah", stored) is False
    assert verify_password("", stored) is False


def test_salt_unik_tiap_panggilan():
    a = hash_password(PASSWORD)
    b = hash_password(PASSWORD)
    assert a != b, "salt harus beda tiap panggilan (rainbow table)"
    assert verify_password(PASSWORD, a) and verify_password(PASSWORD, b)


def test_format_rusak_return_false():
    assert verify_password(PASSWORD, "") is False
    assert verify_password(PASSWORD, "rusak") is False
    assert verify_password(PASSWORD, "pbkdf2_sha256$abc$zz$00") is False
    assert verify_password(PASSWORD, "sha256$120000$aabb$ccdd") is False


# --- POST /api/auth/login -------------------------------------------------------

def test_login_sukses_token_bekerja_di_endpoint_terlindungi(env):
    _create_user(env)
    r = _login(env)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["role"] == "operator"
    assert "login:operator" in data["name"]
    # Token mentah hanya di respons ini; DB menyimpan sha256.
    con = sqlite3.connect(str(env["db_path"]))
    try:
        hashes = [row[0] for row in con.execute("SELECT token_hash FROM api_tokens")]
    finally:
        con.close()
    assert data["token"] not in hashes, "token mentah tidak boleh tersimpan"
    row = env["con"].execute(
        "SELECT * FROM api_tokens WHERE name LIKE 'login:operator%'").fetchone()
    assert row is not None and row["role"] == "operator"

    # Token itu bekerja untuk endpoint terlindungi.
    me = env["client"].get("/api/auth/me",
                           headers={"Authorization": f"Bearer {data['token']}"})
    assert me.status_code == 200, me.text
    assert me.json()["role"] == "operator"


def test_login_password_salah_401(env):
    _create_user(env)
    r = _login(env, password="bukan-password")
    assert r.status_code == 401, r.text
    assert r.json()["error"]["code"] == "invalid_credentials"


def test_login_user_tidak_ada_401_pesan_sama(env):
    _create_user(env)
    wrong_pw = _login(env, password="bukan-password")
    no_user = _login(env, username="hantu", password="apapun-juga")
    assert no_user.status_code == 401, no_user.text
    assert no_user.json() == wrong_pw.json(), \
        "pesan 401 wajib identik: tidak bocorkan field mana yang salah"


def test_login_5x_gagal_429(env):
    _create_user(env)
    for _ in range(5):
        r = _login(env, password="salah")
        assert r.status_code == 401, r.text
    r = _login(env, password=PASSWORD)  # password benar pun diblokir
    assert r.status_code == 429, r.text
    assert r.json()["error"]["code"] == "too_many_attempts"

    # Event warn tercatat.
    events = env["con"].execute(
        "SELECT severity FROM pipeline_events"
        " WHERE event_type='settings.changed' AND severity='warn'").fetchall()
    assert len(events) >= 1


def test_login_sukses_menghapus_counter(env):
    _create_user(env)
    for _ in range(4):
        _login(env, password="salah")
    assert env["con"].execute(
        "SELECT COUNT(*) FROM failed_logins WHERE username='operator'").fetchone()[0] == 4
    assert _login(env).status_code == 200
    assert env["con"].execute(
        "SELECT COUNT(*) FROM failed_logins WHERE username='operator'").fetchone()[0] == 0


def test_login_sukses_event_info(env):
    _create_user(env)
    assert _login(env).status_code == 200
    events = env["con"].execute(
        "SELECT payload FROM pipeline_events"
        " WHERE event_type='settings.changed' AND severity='info'").fetchall()
    payloads = [json.loads(e["payload"]) for e in events]
    assert any(p.get("action") == "login" and p.get("username") == "operator"
               for p in payloads)


# --- POST /api/auth/password ----------------------------------------------------

def test_change_password_butuh_token(env):
    assert env["client"].post("/api/auth/password", json={
        "old_password": "x", "new_password": "y"}).status_code == 401


def test_change_password_lama_salah_403(env):
    _create_user(env)
    headers = _op_headers(env)
    r = env["client"].post("/api/auth/password", headers=headers, json={
        "old_password": "password-lama-salah", "new_password": "password-baru-99"})
    assert r.status_code == 403, r.text
    assert r.json()["error"]["code"] == "wrong_old_password"


def test_change_password_baru_terlalu_pendek_422(env):
    _create_user(env)
    headers = _op_headers(env)
    r = env["client"].post("/api/auth/password", headers=headers, json={
        "old_password": PASSWORD, "new_password": "pendek"})
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == "weak_password"


def test_change_password_sukses_login_password_baru_200(env):
    _create_user(env)
    headers = _op_headers(env)
    new_password = "password-baru-99"
    r = env["client"].post("/api/auth/password", headers=headers, json={
        "old_password": PASSWORD, "new_password": new_password})
    assert r.status_code == 200, r.text

    row = env["con"].execute(
        "SELECT password_hash, updated_at FROM operator_users"
        " WHERE username='operator'").fetchone()
    assert verify_password(new_password, row["password_hash"])
    assert not verify_password(PASSWORD, row["password_hash"])

    # Login dengan password baru; lama ditolak.
    assert _login(env, password=new_password).status_code == 200
    assert _login(env, password=PASSWORD).status_code == 401

    # Event password_changed tercatat, tanpa plaintext.
    events = env["con"].execute(
        "SELECT payload FROM pipeline_events WHERE event_type='settings.changed'").fetchall()
    payloads = " ".join(e["payload"] for e in events)
    assert "password_changed" in payloads
    assert new_password not in payloads and PASSWORD not in payloads


def test_change_password_token_lama_tidak_dicabut(env):
    """Keputusan tercatat: token tetap valid sampai operator logout/manual."""
    _create_user(env)
    headers = _op_headers(env)
    r = env["client"].post("/api/auth/password", headers=headers, json={
        "old_password": PASSWORD, "new_password": "password-baru-99"})
    assert r.status_code == 200
    me = env["client"].get("/api/auth/me", headers=headers)
    assert me.status_code == 200, "token lama tidak boleh dicabut setelah ganti password"


# --- GET /api/auth/me -----------------------------------------------------------

def test_me_tanpa_token_401(env):
    assert env["client"].get("/api/auth/me").status_code == 401


def test_me_token_valid(env):
    headers = _op_headers(env)
    r = env["client"].get("/api/auth/me", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json() == {"name": "op-n18", "role": "operator"}


def test_login_tanpa_password_422(env):
    assert env["client"].post("/api/auth/login", json={"username": "operator"}).status_code == 422


# --- CLI set-password -----------------------------------------------------------

def _run_cli_set_password(db_path, stdin_text: str, username: str | None = None):
    """Jalankan CLI set-password via subprocess dengan stdin pipe di tmp DB."""
    cmd = [sys.executable, "-m", "controlplane.cli", "set-password"]
    if username:
        cmd += ["--username", username]
    return subprocess.run(
        cmd, input=stdin_text, capture_output=True, text=True, timeout=120,
        env={**os.environ, "CP_DB_PATH": str(db_path)},
        cwd=str(pathlib.Path(__file__).resolve().parent.parent),
    )


def test_cli_set_password_stdin_pipe(env, tmp_path, monkeypatch):
    db_path = tmp_path / "control_cli_n18.db"
    monkeypatch.setattr(conn_mod, "DB_PATH", str(db_path))
    conn_mod._local.con = None
    migrate_mod.migrate()

    result = _run_cli_set_password(str(db_path), "password-stdin-99\n", username="operator2")
    assert result.returncode == 0, f"stderr={result.stderr}\nstdout={result.stdout}"
    assert "password diset untuk operator2" in result.stdout
    assert "password-stdin-99" not in result.stdout + result.stderr

    con = sqlite3.connect(str(db_path))
    try:
        row = con.execute("SELECT password_hash FROM operator_users"
                          " WHERE username='operator2'").fetchone()
    finally:
        con.close()
    assert row is not None
    assert verify_password("password-stdin-99", row[0])
    assert "password-stdin-99" not in row[0]


def test_cli_set_password_terlalu_pendek_exit_2(env, tmp_path, monkeypatch):
    db_path = tmp_path / "control_cli_short.db"
    monkeypatch.setattr(conn_mod, "DB_PATH", str(db_path))
    conn_mod._local.con = None
    migrate_mod.migrate()

    result = _run_cli_set_password(str(db_path), "pendek\n")
    assert result.returncode == 2
    con = sqlite3.connect(str(db_path))
    try:
        count = con.execute("SELECT COUNT(*) FROM operator_users").fetchone()[0]
    finally:
        con.close()
    assert count == 0, "password pendek tidak boleh meninggalkan row"


def test_cli_set_password_idempoten_update(env, tmp_path, monkeypatch):
    db_path = tmp_path / "control_cli_update.db"
    monkeypatch.setattr(conn_mod, "DB_PATH", str(db_path))
    conn_mod._local.con = None
    migrate_mod.migrate()

    assert _run_cli_set_password(str(db_path), "password-pertama\n").returncode == 0
    result = _run_cli_set_password(str(db_path), "password-kedua-22\n")
    assert result.returncode == 0, result.stderr

    con = sqlite3.connect(str(db_path))
    try:
        rows = con.execute("SELECT username, password_hash FROM operator_users"
                           " WHERE username='operator'").fetchall()
    finally:
        con.close()
    assert len(rows) == 1, "idempoten: satu row saja"
    assert verify_password("password-kedua-22", rows[0][1])
    assert not verify_password("password-pertama", rows[0][1])


# --- anti-bocor (aturan keras #6) ----------------------------------------------

def _all_db_text(db_path) -> str:
    con = sqlite3.connect(str(db_path))
    try:
        chunks: list[str] = []
        tables = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")]
        for table in tables:
            for row in con.execute(f'SELECT * FROM "{table}"'):
                chunks.append(" ".join("" if v is None else str(v) for v in row))
        return "\n".join(chunks)
    finally:
        con.close()


def test_tidak_ada_plaintext_password_di_db(env, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    _create_user(env)
    r = _login(env)
    assert r.status_code == 200
    r2 = env["client"].post("/api/auth/password", headers=_op_headers(env), json={
        "old_password": PASSWORD, "new_password": "password-baru-99"})
    assert r2.status_code == 200

    snapshot = _all_db_text(env["db_path"])
    assert PASSWORD not in snapshot, "password lama bocor ke DB"
    assert "password-baru-99" not in snapshot, "password baru bocor ke DB"

    captured = "\n".join(rec.getMessage() for rec in caplog.records)
    out, err = capsys.readouterr()
    assert PASSWORD not in captured + out + err
    assert "password-baru-99" not in captured + out + err


def test_login_berulang_tidak_500_dan_cabut_token_lama(env):
    """Regresi: UNIQUE(api_tokens.name) menyebabkan login ke-2 -> 500."""
    _create_user(env)
    r1 = _login(env)
    assert r1.status_code == 200, r1.text
    r2 = _login(env)
    assert r2.status_code == 200, r2.text
    assert r1.json()["name"] != r2.json()["name"]
    # Sesi lama dicabut: token pertama tidak lagi valid.
    me1 = env["client"].get("/api/auth/me",
                            headers={"Authorization": f"Bearer {r1.json()['token']}"})
    assert me1.status_code == 401
    me2 = env["client"].get("/api/auth/me",
                            headers={"Authorization": f"Bearer {r2.json()['token']}"})
    assert me2.status_code == 200
    active = env["con"].execute(
        "SELECT COUNT(*) FROM api_tokens WHERE name LIKE 'login:operator%'"
        " AND revoked_at IS NULL").fetchone()[0]
    assert active == 1
