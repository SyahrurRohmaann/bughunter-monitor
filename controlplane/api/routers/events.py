"""Router events: ingest + list (since_id) (T2.5).

Registry event_type ditegakkan (aturan keras #8: jenis baru wajib masuk
registry sebelum dipakai).
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from controlplane.api import auth
from controlplane.api.errors import APIError
from controlplane.api.schemas import EventIn
from controlplane.db.queries import insert_event, serialize_event
from controlplane.db.registry import is_event_type

router = APIRouter()


@router.post("/api/telemetry/event", tags=["telemetry"], status_code=201)
def ingest_event(request: Request, body: EventIn):
    auth.require_role(request.state.token_row, {"operator", "worker", "verifier"})
    if not is_event_type(body.event_type):
        raise APIError(422, "unknown_event_type",
                       f"event_type tidak terdaftar di registry: {body.event_type}")
    con = _db()
    event_id = insert_event(con, agent_id=body.agent_id, event_type=body.event_type,
                            severity=body.severity, payload=body.payload,
                            target_id=body.target_id, run_id=body.run_id)
    con.commit()  # tanpa commit: WRITE lock ditahan, request berikutnya kena "database is locked".
    return {"id": event_id}


@router.get("/api/events", tags=["telemetry"])
def list_events(request: Request, target_id: str | None = None, event_type: str | None = None,
                severity: str | None = None, since_id: int = 0, limit: int = 50):
    auth.require_role(request.state.token_row, auth.READ)
    con = _db()
    sql = "SELECT * FROM pipeline_events WHERE id > ?"
    params: list = [since_id]
    if target_id:
        sql += " AND target_id = ?"
        params.append(target_id)
    if event_type:
        sql += " AND event_type = ?"
        params.append(event_type)
    if severity:
        sql += " AND severity = ?"
        params.append(severity)
    sql += " ORDER BY id ASC LIMIT ?"
    params.append(limit)
    rows = con.execute(sql, tuple(params)).fetchall()
    last_id = rows[-1]["id"] if rows else since_id
    return {"items": [serialize_event(r) for r in rows], "last_id": last_id}


def _db():
    from controlplane.db.conn import get_conn
    return get_conn()
