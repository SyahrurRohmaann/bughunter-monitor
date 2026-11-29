"""Router settings: model per peran (TN0.6, 04-api-spec.md #32/#33).

Semantik yang ditegakkan:
- `role` di path wajib salah satu dari 4 nilai CHECK DDL; kalau tidak → 422.
- `provider_id` harus ada → 404.
- `model_id` harus ada di `model_catalog` provider itu → 422 (cegah salah ketik
  yang baru ketahuan setelah run mahal dimulai).
- Perubahan hanya berlaku untuk run BERIKUTNYA; run aktif membaca snapshot
  `worker_runs` (02 §3.3). Respons selalu menyertakan `applies_to: next_runs`.
- Setiap perubahan menulis event `settings.changed` (payload tanpa rahasia).
"""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Request

from controlplane.api import auth
from controlplane.api.errors import APIError
from controlplane.api.schemas import RoleSettingIn
from controlplane.db.conn import get_conn, now_utc
from controlplane.db.queries import insert_event
from controlplane.verifier.judge import same_lane

router = APIRouter()

ROLES: tuple[str, ...] = ("worker", "verifier", "judge", "triage")


def serialize_role_setting(role: str, row: sqlite3.Row | None,
                           context_length: int | None = None) -> dict:
    """Role yang belum diset tetap tampil dengan provider_id null (#32)."""
    if row is None:
        return {"role": role, "provider_id": None, "model_id": None, "temperature": None,
                "max_steps": None, "context_compact_ratio": None,
                "context_length": None, "updated_at": None, "applies_to": "next_runs"}
    keys = row.keys()
    ratio = row["context_compact_ratio"] if "context_compact_ratio" in keys else 0.8
    return {
        "role": row["role"],
        "provider_id": row["provider_id"],
        "model_id": row["model_id"],
        "temperature": row["temperature"],
        "max_steps": row["max_steps"],
        "context_compact_ratio": ratio,
        "context_length": context_length,
        "updated_at": row["updated_at"],
        "applies_to": "next_runs",
    }


def _context_length_for(con: sqlite3.Connection, provider_id: str | None,
                        model_id: str | None) -> int | None:
    """Context window model dari cache `model_catalog` (diisi test provider)."""
    if not provider_id or not model_id:
        return None
    row = con.execute(
        "SELECT context_length FROM model_catalog WHERE provider_id = ? AND model_id = ?",
        (provider_id, model_id)).fetchone()
    return row["context_length"] if row is not None else None


def _db() -> sqlite3.Connection:
    return get_conn()


def _validate_role(role: str) -> str:
    if role not in ROLES:
        raise APIError(422, "invalid_role", f"role tidak valid: {role}",
                       {"allowed": list(ROLES)})
    return role


@router.get("/api/settings/roles", tags=["settings"])
def list_role_settings(request: Request):
    auth.require_role(request.state.token_row, auth.READ)
    con = _db()
    rows = {r["role"]: r for r in con.execute("SELECT * FROM role_settings")}
    items = [
        serialize_role_setting(
            role, rows.get(role),
            _context_length_for(con,
                                rows[role]["provider_id"] if role in rows else None,
                                rows[role]["model_id"] if role in rows else None))
        for role in ROLES
    ]
    return {"items": items}


@router.patch("/api/settings/roles/{role}", tags=["settings"])
def update_role_setting(request: Request, role: str, body: RoleSettingIn):
    operator = auth.require_role(request.state.token_row, auth.OPERATOR)
    _validate_role(role)
    con = _db()

    provider = con.execute("SELECT * FROM model_providers WHERE id = ?",
                           (body.provider_id,)).fetchone()
    if provider is None:
        raise APIError(404, "not_found", f"provider tidak ada: {body.provider_id}")

    known = con.execute(
        "SELECT 1 FROM model_catalog WHERE provider_id = ? AND model_id = ?",
        (body.provider_id, body.model_id),
    ).fetchone()
    if known is None:
        raise APIError(422, "unknown_model",
                       "model_id tidak ada di model_catalog provider ini",
                       {"provider_id": body.provider_id, "model_id": body.model_id})

    # Judge lane conflict guard (N3/F-21): hakim wajib di jalur provider/model
    # yang BERBEDA dari worker. Ditolak SEBELUM write apa pun (event hanya untuk
    # write yang lolos).
    other = "worker" if role == "judge" else "judge"
    existing = con.execute(
        "SELECT provider_id, model_id FROM role_settings WHERE role = ?", (other,)
    ).fetchone()
    if existing is not None:
        if same_lane(body.provider_id if role == "judge" else existing["provider_id"],
                     body.model_id if role == "judge" else existing["model_id"],
                     existing["provider_id"] if role == "judge" else body.provider_id,
                     existing["model_id"] if role == "judge" else body.model_id):
            raise APIError(422, "judge_lane_conflict",
                           "judge dan worker wajib memakai PROVIDER berbeda "
                           "(model berbeda saja tidak cukup)",
                           {"judge": {"provider_id": existing["provider_id"] if role == "judge" else body.provider_id,
                                      "model_id": existing["model_id"] if role == "judge" else body.model_id},
                            "worker": {"provider_id": body.provider_id if role == "judge" else existing["provider_id"],
                                       "model_id": body.model_id if role == "judge" else existing["model_id"]}})

    updated_at = now_utc()
    try:
        con.execute("BEGIN IMMEDIATE")
        con.execute(
            "INSERT INTO role_settings (role, provider_id, model_id, temperature, max_steps,"
            " context_compact_ratio, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(role) DO UPDATE SET provider_id=excluded.provider_id,"
            " model_id=excluded.model_id, temperature=excluded.temperature,"
            " max_steps=excluded.max_steps,"
            " context_compact_ratio=excluded.context_compact_ratio,"
            " updated_at=excluded.updated_at",
            (role, body.provider_id, body.model_id, body.temperature, body.max_steps,
             body.context_compact_ratio, updated_at),
        )
        insert_event(
            con, agent_id=auth.token_name(operator), event_type="settings.changed",
            severity="info",
            payload={"role": role, "provider_id": body.provider_id,
                     "model_id": body.model_id, "max_steps": body.max_steps,
                     "temperature": body.temperature,
                     "context_compact_ratio": body.context_compact_ratio},
        )
        con.commit()
    except sqlite3.IntegrityError as exc:
        con.rollback()
        raise APIError(422, "settings_rejected", "role_settings ditolak DB",
                       {"reason": exc.__class__.__name__}) from None
    except Exception:
        con.rollback()
        raise

    row = con.execute("SELECT * FROM role_settings WHERE role = ?", (role,)).fetchone()
    return serialize_role_setting(
        role, row, _context_length_for(con, body.provider_id, body.model_id))
