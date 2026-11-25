"""Tes audit keamanan (TN6.4, `docs/security-audit.md`).

Setiap tes di sini menguji klaim nyata, bukan sekadar keberadaan kode:

| Klaim | Tes |
| --- | --- |
| API key provider tidak pernah tersimpan di DB | `test_key_provider_tidak_tersimpan_di_kolom_text_mana_pun` |
| `api_key_ref` tidak bocor ke respons API mana pun | `test_api_key_ref_tidak_muncul_di_respons_mana_pun` |
| Token disimpan sha256, bukan plaintext | `test_token_disimpan_sha256_bukan_plaintext` |
| File rahasia 0600 (POSIX saja) | `test_file_rahasia_mode_0600` |
| Tidak ada `shell=True`/`eval(`/`exec(` di source | `test_tidak_ada_pola_berbahaya_di_source` |
| `redact_text()` menyembunyikan Bearer & sk- | `test_redact_text_menyembunyikan_bearer_dan_sk` |
| `/api/runs` tanpa token 401; `/healthz` 200 | `test_runs_tanpa_token_401_healthz_200` |

Tidak ada panggilan jaringan nyata (provider test memakai `httpx.MockTransport`
lewat seam yang sama dengan `tests/test_providers_api.py`).
"""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import controlplane.db.conn as conn_mod
from controlplane.api import auth
from controlplane.api.redact import redact_text
from controlplane.db import migrate as migrate_mod
from controlplane.db.seed import seed_switches

SECRET = "sk-audit-keamanan-rahasia-001122334455"
SOURCE_ROOT = Path(__file__).resolve().parent.parent / "controlplane"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db_path = tmp_path / "control_sec.db"
    secrets_dir = tmp_path / "secrets"
    monkeypatch.setattr(conn_mod, "DB_PATH", str(db_path))
    monkeypatch.setenv("CP_SECRETS_DIR", str(secrets_dir))
    conn_mod._local.con = None
    migrate_mod.migrate()
    seed_switches()
    con = conn_mod.get_conn()
    con.execute(
        "INSERT INTO targets (id, program_name, platform, asset_type, primary_host, in_scope_hosts)"
        " VALUES ('t1','Uji','independent','web','app.example.com','[\"*.example.com\"]')")
    con.execute(
        "INSERT INTO worker_runs (id, target_id, role, status) VALUES ('r1','t1','worker','succeeded')")
    con.commit()
    from controlplane.api.main import create_app
    return {"client": TestClient(create_app()), "tmp": tmp_path, "secrets": secrets_dir,
            "db_path": db_path, "con": con}


@pytest.fixture()
def op(env):
    token, _row = auth.create_token("audit-op", "operator")
    return {"Authorization": f"Bearer {token}"}, token


# --- 1. API key tidak di DB ---------------------------------------------------

def _text_columns(con: sqlite3.Connection) -> list[tuple[str, str]]:
    """Semua (tabel, kolom) yang bertipe TEXT/String (termasuk payload JSON)."""
    out: list[tuple[str, str]] = []
    tables = [r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    for table in tables:
        for col in con.execute(f'PRAGMA table_info("{table}")'):
            decl = (col[2] or "").upper()
            if "TEXT" in decl or "CHAR" in decl or "CLOB" in decl or decl == "":
                out.append((table, col[1]))
    return out


def test_key_provider_tidak_tersimpan_di_kolom_text_mana_pun(env, op):
    headers, _token = op
    r = env["client"].post("/api/providers", headers=headers,
                           json={"name": "prov-audit", "base_url": "http://127.0.0.1:9/v1",
                                 "api_key": SECRET})
    assert r.status_code == 201, r.text

    con = env["con"]
    hits: list[str] = []
    for table, column in _text_columns(con):
        for row in con.execute(f'SELECT "{column}" FROM "{table}" WHERE "{column}" IS NOT NULL'):
            value = row[0]
            if isinstance(value, bytes):
                value = value.decode("utf-8", "replace")
            if SECRET in str(value):
                hits.append(f"{table}.{column}")
    assert not hits, f"API key ditemukan di kolom: {hits}"

    # Yang ada hanyalah path file; isi file di luar DB.
    row = con.execute("SELECT api_key_ref FROM model_providers WHERE name='prov-audit'").fetchone()
    assert row is not None
    assert row[0].endswith(".key") and SECRET not in row[0]


# --- 2. api_key_ref tidak di respons API --------------------------------------

def test_api_key_ref_tidak_muncul_di_respons_mana_pun(env, op):
    headers, _token = op
    created = env["client"].post(
        "/api/providers", headers=headers,
        json={"name": "prov-ref", "base_url": "http://127.0.0.1:9/v1", "api_key": SECRET})
    assert created.status_code == 201, created.text
    provider_id = created.json()["id"]
    ref = env["con"].execute("SELECT api_key_ref FROM model_providers WHERE id=?",
                             (provider_id,)).fetchone()[0]

    responses = [
        created,
        env["client"].get("/api/providers", headers=headers),
        env["client"].get("/api/events", headers=headers),
        env["client"].get("/api/runs", headers=headers),
        env["client"].get("/api/runs/r1/messages", headers=headers),
        env["client"].get("/api/runs/r1/tools", headers=headers),
        env["client"].get("/api/findings", headers=headers),
        env["client"].get("/api/targets", headers=headers),
        env["client"].get("/api/telemetry/event", headers=headers),
        env["client"].get(f"/api/targets/{provider_id}", headers=headers),
    ]
    for resp in responses:
        body = resp.text
        assert SECRET not in body, f"key bocor di {resp.request.url}: {body[:200]}"
        assert ref not in body, f"api_key_ref bocor di {resp.request.url}: {body[:300]}"
        assert "api_key_ref" not in body, f"nama kolom api_key_ref muncul di {resp.request.url}"


# --- 3. Token sha256 ----------------------------------------------------------

def test_token_disimpan_sha256_bukan_plaintext(env, op):
    headers, token = op
    assert headers  # pakai fixture
    con = env["con"]
    rows = con.execute("SELECT token_hash FROM api_tokens").fetchall()
    assert rows, "token tidak tersimpan"
    hashes = {r[0] for r in rows}
    assert token not in hashes, "token mentah tersimpan sebagai token_hash"
    assert auth.hash_token(token) in hashes
    for r in rows:
        assert re.fullmatch(r"[0-9a-f]{64}", r[0]), f"token_hash bukan sha256 hex: {r[0]!r}"
    # Dan token mentah tidak muncul di kolom TEXT mana pun.
    for table, column in _text_columns(con):
        for row in con.execute(f'SELECT "{column}" FROM "{table}" WHERE "{column}" IS NOT NULL'):
            assert token not in str(row[0]), f"token mentah di {table}.{column}"


# --- 4. Mode file 0600 (POSIX saja) ------------------------------------------

@pytest.mark.skipif(os.name != "posix",
                    reason="mode file POSIX (0600) tidak dapat diverifikasi di Windows: "
                           "os.chmod di Windows tidak menyimpan bit permission POSIX")
def test_file_rahasia_mode_0600(env, op):
    import stat

    headers, _token = op
    r = env["client"].post("/api/providers", headers=headers,
                           json={"name": "prov-mode", "base_url": "http://127.0.0.1:9/v1",
                                 "api_key": SECRET})
    assert r.status_code == 201, r.text
    provider_id = r.json()["id"]
    path = env["secrets"] / f"provider-{provider_id}.key"
    assert path.exists()
    assert oct(stat.S_IMODE(os.stat(path).st_mode)) == "0o600"
    assert oct(stat.S_IMODE(os.stat(env["secrets"]).st_mode)) == "0o700"


def _posix_mode_rules() -> list[str]:
    """Aturan mode yang dapat diperiksa di platform ini (dipakai audit doc)."""
    return ["file 0600", "direktori 0700"] if os.name == "posix" else []


def test_posix_mode_rules_terdefinisi():
    """Di Windows tes mode ditandai skip, bukan dianggap lulus."""
    if os.name == "posix":
        assert _posix_mode_rules() == ["file 0600", "direktori 0700"]
    else:
        assert _posix_mode_rules() == []


# --- 5. Tidak ada shell=True / eval( / exec( ---------------------------------

DANGEROUS = [
    (re.compile(r"\bshell\s*=\s*True\b"), "shell=True"),
    (re.compile(r"(?<![\w.])eval\s*\("), "eval("),
    (re.compile(r"(?<![\w.])exec\s*\("), "exec("),
    (re.compile(r"\bos\.system\s*\("), "os.system("),
    (re.compile(r"\bos\.popen\s*\("), "os.popen("),
    (re.compile(r"\bpickle\.loads?\s*\("), "pickle"),
]


def test_tidak_ada_pola_berbahaya_di_source():
    """Pindai setiap .py di `controlplane/` (bukan klaim — pembacaan nyata)."""
    files = sorted(SOURCE_ROOT.rglob("*.py"))
    assert files, "tidak ada file .py ditemukan — path SOURCE_ROOT salah"
    findings: list[str] = []
    for path in files:
        text = path.read_text(encoding="utf-8")
        # Definition-of-work docstring bisa menyebut pola; yang dicari kode.
        for lineno, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            for pattern, label in DANGEROUS:
                if pattern.search(line):
                    findings.append(f"{path.relative_to(SOURCE_ROOT)}:{lineno}: {label}")
    assert not findings, "pola berbahaya ditemukan:\n" + "\n".join(findings)


# --- 6. Redaksi ---------------------------------------------------------------

def test_redact_text_menyembunyikan_bearer_dan_sk():
    sk_key = "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6"  # 32 alnum, format OpenAI klasik
    raw = ("Authorization: Bearer supersecrettoken123\n"
           f"x-api-key: {sk_key}\n"
           "Cookie: session=abcdef123456\n"
           "normal text stays")
    out = redact_text(raw)
    assert "supersecrettoken123" not in out
    assert sk_key not in out
    assert "abcdef123456" not in out
    assert "<redacted" in out
    assert "normal text stays" in out


def test_redact_text_tidak_merusak_non_rahasia():
    text = "worker started; target app.example.com; 200 OK"
    assert redact_text(text) == text


def test_sk_dengan_tanda_hubung_diredaksi():
    """SA-01 diperbaiki di N7: pola `sk-` kini menerima `-`/`_` di dalam key.

    Key bergaya `sk-proj-...` (format OpenAI baru) dan `sk-ant-api03-...`
    (Anthropic) TIDAK boleh lolos utuh.
    """
    for key in ("sk-proj-AbCdEf0123456789AbCdEf0123456789",
                "sk-ant-api03-AbCdEf0123456789AbCdEf0123456789-xyz",
                "sk-live_0123456789AbCdEf0123456789"):
        out = redact_text(f"x-api-key: {key}")
        assert key not in out, f"key bocor: {key}"
        assert "<redacted" in out


# --- 7. Auth gate -------------------------------------------------------------

def test_runs_tanpa_token_401_healthz_200(env):
    client = env["client"]
    r = client.get("/api/runs")
    assert r.status_code == 401, r.text
    assert r.json()["error"]["code"] == "unauthorized"

    h = client.get("/healthz")
    assert h.status_code == 200, h.text
    assert h.json()["status"] in ("ok", "degraded")


def test_ws_tanpa_token_ditolak(env):
    """WS wajib token (04-api-spec §6); tanpa token ditutup 4401."""
    from starlette.websockets import WebSocketDisconnect

    from controlplane.api import ws as ws_mod

    with pytest.raises(WebSocketDisconnect) as exc:
        with env["client"].websocket_connect("/ws") as ws:
            ws.receive_json()
    assert exc.value.code == ws_mod.CLOSE_UNAUTHORIZED


def test_sha256_helper_konsisten():
    """Sanity: hash_token tidak menyimpan bentuk lain apa pun."""
    assert auth.hash_token("abc") == hashlib.sha256(b"abc").hexdigest()
