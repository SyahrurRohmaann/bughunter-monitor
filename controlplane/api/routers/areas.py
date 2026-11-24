"""Router areas: POST /api/targets/{id}/areas + PATCH /api/areas/{id} (T3.3).

Validasi state machine 6.2: `closed` tanpa verdict → 409;
`blocked` tanpa blocker_reason → 422.
"""

from __future__ import annotations

import json
import sqlite3

from fastapi import APIRouter, Request

from controlplane.api import auth
from controlplane.api.errors import APIError
from controlplane.api.routers.serialize import serialize_area
from controlplane.api.schemas import AreaIn, AreaUpdate
from controlplane.db.queries import insert_event

router = APIRouter()


@router.get("/api/targets/{id}/areas", tags=["areas"])
def list_areas(request: Request, id: str):
    auth.require_role(request.state.token_row, auth.READ)
    con = _db()
    if con.execute("SELECT 1 FROM targets WHERE id = ?", (id,)).fetchone() is None:
        raise APIError(404, "not_found", f"target tidak ada: {id}")
    rows = con.execute("SELECT * FROM target_areas WHERE target_id = ? ORDER BY id", (id,)).fetchall()
    return {"items": [serialize_area(r) for r in rows]}


@router.post("/api/targets/{id}/areas", tags=["areas"], status_code=201)
def create_area(request: Request, id: str, body: AreaIn):
    auth.require_role(request.state.token_row, auth.WORKER)
    con = _db()
    if con.execute("SELECT 1 FROM targets WHERE id = ?", (id,)).fetchone() is None:
        raise APIError(404, "not_found", f"target tidak ada: {id}")
    if body.id in (None, "") or ":" not in body.id:
        raise APIError(422, "invalid_area_id", "area id wajib berbentuk '<target_id>:<scope>'")
    try:
        con.execute(
            "INSERT INTO target_areas (id, target_id, scope, bug_classes)"
            " VALUES (?, ?, ?, ?)",
            (body.id, id, body.scope, json.dumps(body.bug_classes)),
        )
        con.commit()
    except sqlite3.IntegrityError as exc:
        raise APIError(422, "invalid_area", str(exc)) from exc
    row = con.execute("SELECT * FROM target_areas WHERE id = ?", (body.id,)).fetchone()
    return serialize_area(row)


@router.patch("/api/areas/{id}", tags=["areas"])
def update_area(request: Request, id: str, body: AreaUpdate):
    auth.require_role(request.state.token_row, auth.WORKER | auth.OPERATOR)
    con = _db()
    row = con.execute("SELECT * FROM target_areas WHERE id = ?", (id,)).fetchone()
    if row is None:
        raise APIError(404, "not_found", f"area tidak ada: {id}")
    # Validasi 6.2 sebelum transisi (DB CHECK juga menegakkan).
    if body.status == "closed" and not body.verdict:
        raise APIError(409, "verdict_required", "area `closed` wajib `verdict` terisi")
    if body.status == "blocked" and not body.blocker_reason:
        raise APIError(422, "blocker_reason_required", "area `blocked` wajib `blocker_reason`")
    sets = ["status = ?", "updated_at = CURRENT_TIMESTAMP"]
    params: list = [body.status]
    if body.blocker_reason is not None:
        sets.append("blocker_reason = ?")
        params.append(body.blocker_reason)
    if body.verdict is not None:
        sets.append("verdict = ?")
        params.append(body.verdict)
    params.append(id)
    try:
        con.execute(f"UPDATE target_areas SET {', '.join(sets)} WHERE id = ?", tuple(params))
    except sqlite3.IntegrityError as exc:
        raise APIError(409, "illegal_transition", str(exc)) from exc
    insert_event(
        con,
        agent_id=request.state.token_row["name"],
        event_type="tool.call",
        severity="info",
        payload={"action": "area_update", "area_id": id, "from": row["status"], "to": body.status},
        target_id=row["target_id"],
    )
    con.commit()
    return serialize_area(con.execute("SELECT * FROM target_areas WHERE id = ?", (id,)).fetchone())


def _db():
    from controlplane.db.conn import get_conn
    return get_conn()
