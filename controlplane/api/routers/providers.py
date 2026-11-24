"""Router providers: CRUD + test koneksi + katalog model (TN0.4/TN0.5).

04-api-spec.md #26–#30. Aturan keras #6 adalah alasan utama modul ini ada:

- `api_key` hanya diterima (write-only) dan langsung ditulis ke file `0600`
  di `CP_SECRETS_DIR`; DB hanya menyimpan path (`api_key_ref`).
- Tidak ada respons, event, log, atau pesan error yang memuat key.
- Bila penulisan file gagal, transaksi DB dibatalkan.

`GET /api/models` tinggal di modul yang sama karena katalog adalah cache
milik provider (04-api-spec.md #31).
"""

from __future__ import annotations

import sqlite3
import time
import uuid

import httpx
from fastapi import APIRouter, Request, Response

from controlplane import secrets as secret_store
from controlplane.api import auth
from controlplane.api.errors import APIError
from controlplane.api.schemas import ProviderIn, ProviderUpdate
from controlplane.db.conn import get_conn, now_utc
from controlplane.db.queries import insert_event

router = APIRouter()

# Test seam: tes memasang `httpx.MockTransport` di sini supaya TIDAK ada
# panggilan jaringan nyata saat `pytest`.
_TRANSPORT: httpx.BaseTransport | None = None

_TEST_TIMEOUT_S = 10.0


# --- serialisasi -------------------------------------------------------------

def serialize_provider(row: sqlite3.Row) -> dict:
    """Objek Provider API — sengaja TIDAK memuat `api_key_ref`/`api_key`."""
    return {
        "id": row["id"],
        "name": row["name"],
        "base_url": row["base_url"],
        "api_mode": row["api_mode"],
        "enabled": bool(row["enabled"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def serialize_model(row: sqlite3.Row) -> dict:
    return {
        "provider_id": row["provider_id"],
        "model_id": row["model_id"],
        "context_length": row["context_length"],
        "fetched_at": row["fetched_at"],
    }


# --- helper ------------------------------------------------------------------

def _db() -> sqlite3.Connection:
    return get_conn()


def _operator(request: Request) -> dict:
    return auth.require_role(request.state.token_row, auth.OPERATOR)


def _get_provider_or_404(con: sqlite3.Connection, provider_id: str) -> sqlite3.Row:
    row = con.execute("SELECT * FROM model_providers WHERE id = ?", (provider_id,)).fetchone()
    if row is None:
        raise APIError(404, "not_found", f"provider tidak ada: {provider_id}")
    return row


def _normalize_base_url(base_url: str) -> str:
    """Tanpa trailing slash (03-database-schema.md §2 contoh)."""
    return base_url.rstrip("/")


def _write_key_or_500(provider_id: str, api_key: str) -> str:
    """Tulis key ke file 0600. Return api_key_ref.

    Pesan error hanya menyebut tahap; isi key tidak pernah ikut.
    """
    try:
        return secret_store.write_key(provider_id, api_key)
    except secret_store.SecretWriteError:
        raise APIError(500, "secret_write_failed",
                       "gagal menyimpan rahasia provider; provider tidak dibuat") from None


def _rollback_quietly(con: sqlite3.Connection) -> None:
    try:
        con.rollback()
    except sqlite3.Error:
        pass


def _delete_key_quietly(provider_id: str) -> None:
    secret_store.delete_key(provider_id)


def _insert_provider_event(con: sqlite3.Connection, operator: dict, provider_id: str,
                           action: str) -> None:
    """Event `provider.changed` — payload hanya id + aksi (tanpa key/base_url)."""
    insert_event(con, agent_id=auth.token_name(operator), event_type="provider.changed",
                 severity="info", payload={"provider_id": provider_id, "action": action})


def _is_unique_violation(exc: sqlite3.IntegrityError) -> bool:
    return "UNIQUE" in str(exc).upper()


# --- endpoint CRUD -----------------------------------------------------------

@router.get("/api/providers", tags=["providers"])
def list_providers(request: Request, enabled: bool | None = None,
                   limit: int = 50, offset: int = 0):
    auth.require_role(request.state.token_row, auth.READ)
    con = _db()
    sql = "SELECT * FROM model_providers WHERE 1=1"
    params: list = []
    if enabled is not None:
        sql += " AND enabled = ?"
        params.append(1 if enabled else 0)
    total = con.execute(f"SELECT COUNT(*) AS n FROM ({sql})", params).fetchone()["n"]
    sql += " ORDER BY created_at DESC, name ASC LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    rows = con.execute(sql, tuple(params)).fetchall()
    return {"items": [serialize_provider(r) for r in rows], "total": total}


@router.post("/api/providers", tags=["providers"], status_code=201)
def create_provider(request: Request, body: ProviderIn):
    operator = _operator(request)
    con = _db()
    provider_id = str(uuid.uuid4())
    base_url = _normalize_base_url(body.base_url)

    if con.execute("SELECT 1 FROM model_providers WHERE name = ?", (body.name,)).fetchone():
        raise APIError(409, "duplicate_provider", f"nama provider sudah ada: {body.name}")

    # Key ditulis DULU; bila gagal, tidak ada row provider sama sekali.
    api_key_ref = _write_key_or_500(provider_id, body.api_key.get_secret_value())

    try:
        con.execute("BEGIN IMMEDIATE")
        con.execute(
            "INSERT INTO model_providers (id, name, base_url, api_key_ref, api_mode, enabled)"
            " VALUES (?, ?, ?, ?, ?, 1)",
            (provider_id, body.name, base_url, api_key_ref, body.api_mode),
        )
        _insert_provider_event(con, operator, provider_id, "created")
        con.commit()
    except sqlite3.IntegrityError as exc:
        _rollback_quietly(con)
        _delete_key_quietly(provider_id)  # jangan tinggalkan file yatim
        if _is_unique_violation(exc):
            raise APIError(409, "duplicate_provider",
                           f"nama provider sudah ada: {body.name}") from None
        raise
    except Exception:
        _rollback_quietly(con)
        _delete_key_quietly(provider_id)
        raise

    row = con.execute("SELECT * FROM model_providers WHERE id = ?", (provider_id,)).fetchone()
    return serialize_provider(row)


@router.patch("/api/providers/{id}", tags=["providers"])
def update_provider(request: Request, id: str, body: ProviderUpdate):
    operator = _operator(request)
    con = _db()
    row = _get_provider_or_404(con, id)

    fields: dict = {}
    if body.name is not None:
        fields["name"] = body.name
    if body.base_url is not None:
        fields["base_url"] = _normalize_base_url(body.base_url)
    if body.api_mode is not None:
        fields["api_mode"] = body.api_mode
    if body.enabled is not None:
        fields["enabled"] = 1 if body.enabled else 0

    # Bila key berubah: tulis file SEBELUM commit. Gagal tulis -> tidak ada
    # kolom yang berubah (transaksi belum dibuka).
    if body.api_key is not None:
        _write_key_or_500(id, body.api_key.get_secret_value())

    if not fields and body.api_key is None:
        # Tidak ada perubahan: tetap kembalikan state sekarang (idempoten).
        return serialize_provider(row)

    try:
        con.execute("BEGIN IMMEDIATE")
        if fields:
            sets = ", ".join(f"{col} = ?" for col in fields)
            con.execute(
                f"UPDATE model_providers SET {sets}, updated_at = ? WHERE id = ?",
                (*fields.values(), now_utc(), id),
            )
        else:
            con.execute("UPDATE model_providers SET updated_at = ? WHERE id = ?",
                        (now_utc(), id))
        _insert_provider_event(con, operator, id, "updated")
        con.commit()
    except sqlite3.IntegrityError as exc:
        _rollback_quietly(con)
        if _is_unique_violation(exc):
            raise APIError(409, "duplicate_provider",
                           f"nama provider sudah ada: {body.name}") from None
        raise
    except Exception:
        _rollback_quietly(con)
        raise

    updated = con.execute("SELECT * FROM model_providers WHERE id = ?", (id,)).fetchone()
    return serialize_provider(updated)


@router.delete("/api/providers/{id}", tags=["providers"], status_code=204)
def delete_provider(request: Request, id: str):
    operator = _operator(request)
    con = _db()
    _get_provider_or_404(con, id)

    roles = [r["role"] for r in con.execute(
        "SELECT role FROM role_settings WHERE provider_id = ? ORDER BY role", (id,))]
    if roles:
        raise APIError(409, "provider_in_use", "provider masih dipakai role_settings",
                       {"roles": roles})

    try:
        con.execute("BEGIN IMMEDIATE")
        con.execute("DELETE FROM model_providers WHERE id = ?", (id,))
        _insert_provider_event(con, operator, id, "deleted")
        con.commit()
    except sqlite3.IntegrityError:
        _rollback_quietly(con)
        # race: role_settings dibuat di antara cek dan DELETE (FK RESTRICT).
        roles = [r["role"] for r in con.execute(
            "SELECT role FROM role_settings WHERE provider_id = ? ORDER BY role", (id,))]
        raise APIError(409, "provider_in_use", "provider masih dipakai role_settings",
                       {"roles": roles}) from None
    except Exception:
        _rollback_quietly(con)
        raise

    _delete_key_quietly(id)  # file rahasia ikut provider
    return Response(status_code=204)


# --- test koneksi + katalog --------------------------------------------------

def _client(timeout: float) -> httpx.Client:
    if _TRANSPORT is not None:
        return httpx.Client(transport=_TRANSPORT, timeout=timeout)
    return httpx.Client(timeout=timeout)


def _parse_models(payload: object) -> list[dict]:
    """Terima `{data: [...]}` atau list langsung; ambil id + context length."""
    entries = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(entries, list):
        return []
    out: list[dict] = []
    for item in entries:
        if isinstance(item, str):
            out.append({"model_id": item, "context_length": None})
            continue
        if not isinstance(item, dict):
            continue
        model_id = item.get("id") or item.get("model_id") or item.get("name")
        if not isinstance(model_id, str) or not model_id:
            continue
        ctx = item.get("context_length", item.get("context_window"))
        ctx = ctx if isinstance(ctx, int) and ctx > 0 else None
        out.append({"model_id": model_id, "context_length": ctx})
    return out


def _fetch_models(base_url: str, api_key: str) -> tuple[list[dict], int]:
    """GET {base_url}/models dengan Bearer dari file. Return (models, latency_ms).

    Error sengaja generik: status/kelas exception saja, tanpa key, tanpa body
    respons provider (body bisa memantulkan header Authorization).
    """
    started = time.monotonic()
    try:
        with _client(_TEST_TIMEOUT_S) as client:
            resp = client.get(f"{base_url}/models",
                              headers={"Authorization": f"Bearer {api_key}"})
    except httpx.HTTPError as exc:
        raise APIError(502, "provider_unreachable",
                       "provider tidak bisa dihubungi",
                       {"error_class": exc.__class__.__name__}) from None
    latency_ms = int((time.monotonic() - started) * 1000)

    if resp.status_code in (401, 403):
        raise APIError(502, "provider_unauthorized",
                       "provider menolak kredensial (401/403)",
                       {"status": resp.status_code})
    if resp.status_code >= 400:
        raise APIError(502, "provider_unreachable",
                       "provider mengembalikan status error",
                       {"status": resp.status_code})

    try:
        payload = resp.json()
    except ValueError:
        raise APIError(502, "provider_unreachable",
                       "respons provider bukan JSON") from None
    return _parse_models(payload), latency_ms


@router.post("/api/providers/{id}/test", tags=["providers"])
def test_provider(request: Request, id: str):
    operator = _operator(request)
    con = _db()
    row = _get_provider_or_404(con, id)

    try:
        # Baca dari `api_key_ref` yang tersimpan (sumber kebenaran), bukan
        # menebak ulang path dari id.
        api_key = secret_store.read_key_path(row["api_key_ref"])
    except secret_store.SecretWriteError:
        raise APIError(502, "provider_unreachable",
                       "file rahasia provider tidak bisa dibaca") from None

    models, latency_ms = _fetch_models(row["base_url"], api_key)
    tested_at = now_utc()

    try:
        con.execute("BEGIN IMMEDIATE")
        # Cache katalog = daftar model terkini; refresh penuh agar model yang
        # sudah hilang tidak lolos validasi PATCH role_settings.
        con.execute("DELETE FROM model_catalog WHERE provider_id = ?", (id,))
        con.executemany(
            "INSERT INTO model_catalog (provider_id, model_id, context_length, fetched_at)"
            " VALUES (?, ?, ?, ?)",
            [(id, m["model_id"], m["context_length"], tested_at) for m in models],
        )
        _insert_provider_event(con, operator, id, "tested")
        con.commit()
    except Exception:
        _rollback_quietly(con)
        raise

    rows = con.execute(
        "SELECT * FROM model_catalog WHERE provider_id = ? ORDER BY model_id", (id,)
    ).fetchall()
    return {"ok": True, "latency_ms": latency_ms, "tested_at": tested_at,
            "models": [serialize_model(r) for r in rows]}


@router.get("/api/models", tags=["models"])
def list_models(request: Request, provider_id: str | None = None, q: str | None = None,
                limit: int = 50, offset: int = 0):
    auth.require_role(request.state.token_row, auth.READ)
    con = _db()
    sql = "SELECT * FROM model_catalog WHERE 1=1"
    params: list = []
    if provider_id:
        sql += " AND provider_id = ?"
        params.append(provider_id)
    if q:
        sql += " AND model_id LIKE ?"
        params.append(f"%{q}%")
    total = con.execute(f"SELECT COUNT(*) AS n FROM ({sql})", params).fetchone()["n"]
    sql += " ORDER BY provider_id, model_id LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    rows = con.execute(sql, tuple(params)).fetchall()
    return {"items": [serialize_model(r) for r in rows], "total": total}
