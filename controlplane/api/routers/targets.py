"""Router targets: CRUD + quarantine + requeue (T2.4)."""

from __future__ import annotations

import json
import sqlite3

from fastapi import APIRouter, Request, Response

from controlplane.api import auth
from controlplane.api.errors import APIError
from controlplane.api.routers.serialize import serialize_area
from controlplane.api.schemas import TargetIn, TargetUpdate
from controlplane.db import transitions as tr
from controlplane.db.conn import now_utc
from controlplane.db.queries import get_target, insert_event, serialize_target

router = APIRouter()


def _require_operator(request: Request) -> dict:
    return auth.require_role(request.state.token_row, auth.OPERATOR)


def _serialize(con, row) -> dict:
    return serialize_target(row, con)


@router.get("/api/targets", tags=["targets"])
def list_targets(request: Request, status: str | None = None, q: str | None = None,
                 limit: int = 50, offset: int = 0):
    auth.require_role(request.state.token_row, auth.READ)
    con = _db()
    sql = "SELECT * FROM targets WHERE 1=1"
    params: list = []
    if status:
        sql += " AND status = ?"
        params.append(status)
    if q:
        sql += " AND (id LIKE ? OR program_name LIKE ? OR primary_host LIKE ?)"
        params.extend([f"%{q}%"] * 3)
    total = con.execute(f"SELECT COUNT(*) AS n FROM ({sql})", params).fetchone()["n"]
    sql += " ORDER BY priority ASC, created_at DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    rows = con.execute(sql, params).fetchall()
    return {"items": [_serialize(con, r) for r in rows], "total": total}


@router.post("/api/targets", tags=["targets"], status_code=201)
def create_target(request: Request, body: TargetIn):
    operator = _require_operator(request)
    con = _db()
    if get_target(con, body.id):
        raise APIError(409, "duplicate_target", f"target id sudah ada: {body.id}")
    try:
        con.execute(
            "INSERT INTO targets (id, program_name, platform, asset_type, primary_host,"
            " in_scope_hosts, login_required, login_gate_note, max_attempts)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (body.id, body.program_name, body.platform, body.asset_type, body.primary_host,
             json.dumps(body.in_scope_hosts), int(body.login_required), body.login_gate_note,
             body.max_attempts),
        )
        row = tr.transition_target(con, row_id=body.id, from_status=None, to_status="queued",
                                   actor=auth.token_name(operator), trigger="create")
    except sqlite3.IntegrityError as exc:
        raise APIError(422, "invalid_target", str(exc)) from exc
    return _serialize(con, row)


@router.get("/api/targets/{id}", tags=["targets"])
def get_target_by_id(request: Request, id: str):
    auth.require_role(request.state.token_row, auth.READ)
    con = _db()
    row = get_target(con, id)
    if row is None:
        raise APIError(404, "not_found", f"target tidak ada: {id}")
    data = _serialize(con, row)
    areas = con.execute("SELECT * FROM target_areas WHERE target_id = ? ORDER BY id", (id,)).fetchall()
    data["areas"] = [serialize_area(a) for a in areas]
    return data


@router.patch("/api/targets/{id}", tags=["targets"])
def update_target(request: Request, id: str, body: TargetUpdate):
    operator = _require_operator(request)
    con = _db()
    row = get_target(con, id)
    if row is None:
        raise APIError(404, "not_found", f"target tidak ada: {id}")
    sets, params = [], []
    if body.in_scope_hosts is not None:
        sets.append("in_scope_hosts = ?")
        params.append(json.dumps(body.in_scope_hosts))
    if body.max_attempts is not None:
        sets.append("max_attempts = ?")
        params.append(body.max_attempts)
    if body.login_gate_note is not None:
        sets.append("login_gate_note = ?")
        params.append(body.login_gate_note)
    if body.priority is not None:
        sets.append("priority = ?")
        params.append(body.priority)
    if sets:
        sets.append("updated_at = ?")
        params.append(now_utc())
        params.append(id)
        con.execute(f"UPDATE targets SET {', '.join(sets)} WHERE id = ?", tuple(params))
        con.commit()
    insert_event(con, agent_id=auth.token_name(operator), event_type="target.status_changed",
                 severity="info", payload={"action": "patch_target", "target_id": id,
                                            "fields": body.model_dump(exclude_unset=True)},
                 target_id=id)
    con.commit()
    return _serialize(con, get_target(con, id))


class QuarantineBody:
    reason: str


@router.post("/api/targets/{id}/quarantine", tags=["targets"])
def quarantine_target(request: Request, id: str, body: dict):
    operator = _require_operator(request)
    reason = (body.get("reason") or "").strip()
    if not reason:
        raise APIError(400, "reason_required", "quarantine wajib `reason` tidak kosong")
    con = _db()
    row = get_target(con, id)
    if row is None:
        raise APIError(404, "not_found", f"target tidak ada: {id}")
    try:
        tr.transition_target(
            con, row_id=id, from_status=row["status"], to_status="quarantined",
            actor=auth.token_name(operator), trigger="operator_quarantine",
            payload={"reason": reason, "entity": "targets"},
            extra_sets="quarantine_reason = ?, quarantined_at = ?",
            extra_params=(reason, now_utc()),
        )
    except tr.TransitionError as exc:
        raise APIError(409, "illegal_transition", str(exc)) from exc
    return _serialize(con, get_target(con, id))


@router.post("/api/targets/{id}/requeue", tags=["targets"])
def requeue_target(request: Request, id: str, body: dict):
    operator = _require_operator(request)
    reset = bool(body.get("reset_attempts", False))
    con = _db()
    row = get_target(con, id)
    if row is None:
        raise APIError(404, "not_found", f"target tidak ada: {id}")
    extra_sets = "attempt_count = 0, last_attempt_at = NULL" if reset else ""
    extra_params = () if reset else ()
    try:
        tr.transition_target(
            con, row_id=id, from_status=row["status"], to_status="queued",
            actor=auth.token_name(operator), trigger="requeue",
            payload={"reset_attempts": reset, "entity": "targets"},
            extra_sets=extra_sets, extra_params=extra_params,
        )
    except tr.TransitionError as exc:
        raise APIError(409, "illegal_transition", str(exc)) from exc
    return _serialize(con, get_target(con, id))


@router.delete("/api/targets/{id}", tags=["targets"], status_code=204)
def delete_target(request: Request, id: str):
    """Hapus target (operator).

    Guard: target `active` ditolak (409 target_active) dan bila ada
    `worker_runs` status `running` (409 target_has_running_run) — keluarinya
    proses, jangan paksa. FK CASCADE menghapus areas/findings/gates/runs.
    `pipeline_events` append-only: trigger melarang UPDATE, termasuk UPDATE
    implisit dari `ON DELETE SET NULL` pada `pipeline_events.target_id`. Event
    audit ditulis dengan `target_id=NULL` dan id disimpan di payload; event lama
    yang masih mereferensikan target membuat DELETE ditolak (target_has_events).
    """
    operator = _require_operator(request)
    con = _db()
    row = get_target(con, id)
    if row is None:
        raise APIError(404, "not_found", f"target tidak ada: {id}")
    if row["status"] == "active":
        raise APIError(409, "target_active", f"target {id} sedang active, tidak bisa dihapus")
    running = con.execute(
        "SELECT COUNT(*) AS n FROM worker_runs WHERE target_id = ? AND status = 'running'",
        (id,)).fetchone()["n"]
    if running:
        raise APIError(409, "target_has_running_run",
                       f"target {id} punya {running} run yang masih berjalan, nonaktifkan dulu")
    events = con.execute(
        "SELECT COUNT(*) AS n FROM pipeline_events WHERE target_id = ?", (id,)).fetchone()["n"]
    if events:
        raise APIError(409, "target_has_events",
                       f"target {id} punya {events} event; pipeline_events append-only, hapus ditolak")
    try:
        con.execute("BEGIN IMMEDIATE")
        insert_event(con, agent_id=auth.token_name(operator),
                     event_type="target.status_changed", severity="warn",
                     payload={"from": row["status"], "to": "deleted",
                              "trigger": "operator_delete", "target_id": id},
                     target_id=None)
        con.execute("DELETE FROM targets WHERE id = ?", (id,))
        con.commit()
    except sqlite3.IntegrityError as exc:
        con.rollback()
        raise APIError(409, "target_not_deletable", str(exc)) from None
    return Response(status_code=204)


def _db():
    from controlplane.db.conn import get_conn
    return get_conn()
