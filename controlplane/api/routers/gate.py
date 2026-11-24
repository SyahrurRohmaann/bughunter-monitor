"""Router gate: check, approvals, resolve (T3.4, T3.6).

- `/api/gate/check/{target_id}` selalu HTTP 200 (allow/hold/deny).
- POST approvals: worker membuat gate pending → target `blocked`; 409 duplikat.
- Resolve: operator; final; approved → queued, rejected → quarantined.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Request

from controlplane.api import auth
from controlplane.api.errors import APIError
from controlplane.api.routers.serialize import serialize_gate
from controlplane.api.schemas import ApprovalIn, ApprovalResolveIn, GateCheckOut
from controlplane.db.conn import now_utc
from controlplane.db.queries import insert_event, pending_gate
from controlplane.db.seed import get_switches

router = APIRouter()


@router.get("/api/gate/check/{target_id}", tags=["gate"])
def gate_check(request: Request, target_id: str):
    """Worker gate query — selalu 200 meski deny (invarian 04-api-spec §7.6)."""
    auth.require_role(request.state.token_row, auth.WORKER)
    switches = get_switches()
    if switches.get("kill_switch_active") == "1":
        return GateCheckOut(decision="deny", reason_code="kill_switch",
                            message="kill switch aktif; semua pekerjaan dihentikan",
                            retry_after_seconds=None)
    if switches.get("scheduler_status") == "paused":
        return GateCheckOut(decision="hold", reason_code="scheduler_paused",
                            message="scheduler paused; heartbeat tetap dikirim",
                            retry_after_seconds=30)
    if switches.get("drain_mode") == "1":
        return GateCheckOut(decision="allow", reason_code="drain",
                            message="drain mode; worker berjalan sampai selesai",
                            retry_after_seconds=None)
    return GateCheckOut(decision="allow", reason_code="ok", message="diizinkan lanjut",
                        retry_after_seconds=None)


@router.get("/api/gate/approvals", tags=["gate"])
def list_approvals(request: Request, status: str | None = None, target_id: str | None = None,
                   limit: int = 50, offset: int = 0):
    auth.require_role(request.state.token_row, auth.READ)
    con = _db()
    sql = "SELECT * FROM gate_approvals WHERE 1=1"
    params: list = []
    if status:
        sql += " AND status = ?"
        params.append(status)
    if target_id:
        sql += " AND target_id = ?"
        params.append(target_id)
    total = con.execute(f"SELECT COUNT(*) AS n FROM ({sql})", params).fetchone()["n"]
    sql += " ORDER BY created_at DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    rows = con.execute(sql, tuple(params)).fetchall()
    return {"items": [serialize_gate(r) for r in rows], "total": total}


@router.post("/api/gate/approvals", tags=["gate"], status_code=201)
def create_approval(request: Request, body: ApprovalIn):
    worker = auth.require_role(request.state.token_row, auth.WORKER)
    con = _db()
    target = con.execute("SELECT * FROM targets WHERE id = ?", (body.target_id,)).fetchone()
    if target is None:
        raise APIError(404, "not_found", f"target tidak ada: {body.target_id}")
    if pending_gate(con, body.target_id):
        raise APIError(409, "duplicate_pending_gate",
                       f"gate pending sudah ada untuk target {body.target_id}")
    approval_id = str(uuid.uuid4())
    context = _redact_context(body.context_data)
    con.execute(
        "INSERT INTO gate_approvals (id, target_id, gate_name, required_action, context_data)"
        " VALUES (?, ?, ?, ?, ?)",
        (approval_id, body.target_id, body.gate_name, body.required_action,
         _json(context)),
    )
    # transisi terpusat: active -> blocked (6.1).
    from controlplane.db import transitions as tr
    tr.transition_target(con, row_id=body.target_id, from_status=target["status"],
                         to_status="blocked", actor=worker["name"], trigger="gate_pending",
                         payload={"gate_name": body.gate_name, "approval_id": approval_id})
    insert_event(con, agent_id=worker["name"], event_type="gate.blocked", severity="warn",
                 payload={"approval_id": approval_id, "gate_name": body.gate_name},
                 target_id=body.target_id)
    con.commit()
    return serialize_gate(con.execute("SELECT * FROM gate_approvals WHERE id = ?",
                                      (approval_id,)).fetchone())


@router.post("/api/gate/approvals/{id}/resolve", tags=["gate"])
def resolve_approval(request: Request, id: str, body: ApprovalResolveIn):
    operator = auth.require_role(request.state.token_row, auth.OPERATOR)
    con = _db()
    row = con.execute("SELECT * FROM gate_approvals WHERE id = ?", (id,)).fetchone()
    if row is None:
        raise APIError(404, "not_found", f"approval tidak ada: {id}")
    if row["status"] != "pending":
        raise APIError(409, "already_resolved", f"approval sudah {row['status']} (final)")
    resolution = body.resolution_data
    con.execute(
        "UPDATE gate_approvals SET status=?, resolved_at=?, resolution_data=? WHERE id=?",
        (body.decision, now_utc(), _json(resolution), id),
    )
    from controlplane.db import transitions as tr
    if body.decision == "approved":
        tr.transition_target(con, row_id=row["target_id"], from_status="blocked",
                             to_status="queued", actor=auth.token_name(operator),
                             trigger="gate_approved", payload={"approval_id": id})
    else:
        target = con.execute("SELECT status FROM targets WHERE id=?", (row["target_id"],)).fetchone()
        reason = f"gate {row['gate_name']} rejected"
        tr.transition_target(con, row_id=row["target_id"], from_status=target["status"],
                             to_status="quarantined", actor=auth.token_name(operator),
                             trigger="gate_rejected",
                             payload={"approval_id": id, "quarantine_reason": reason},
                             extra_sets="quarantine_reason = ?, quarantined_at = ?",
                             extra_params=(reason, now_utc()))
    insert_event(con, agent_id=auth.token_name(operator), event_type="gate.resolved",
                 severity="info", payload={"approval_id": id, "decision": body.decision,
                                           "resolution_data": resolution},
                 target_id=row["target_id"])
    con.commit()
    return serialize_gate(con.execute("SELECT * FROM gate_approvals WHERE id = ?", (id,)).fetchone())


def _redact_context(context: dict | None) -> dict:
    if not context:
        return None
    cleaned = dict(context)
    for key in ("password", "token", "session", "cookie", "authorization"):
        if key in cleaned:
            cleaned[key] = "<secret_ref-required>"
    return cleaned


def _json(obj):
    import json
    return json.dumps(obj, ensure_ascii=False) if obj is not None else None


def _db():
    from controlplane.db.conn import get_conn
    return get_conn()
