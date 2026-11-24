"""Router runs: list + stop (T2.7).

Stop memicu killpg; run `killed` (aturan keras #2: mati lewat os.killpg).
"""

from __future__ import annotations

import os
import signal

from fastapi import APIRouter, Request

from controlplane.api import auth
from controlplane.api.errors import APIError
from controlplane.api.routers.serialize import serialize_run
from controlplane.db.conn import now_utc
from controlplane.db.queries import insert_event

router = APIRouter()


@router.get("/api/runs", tags=["telemetry"])
def list_runs(request: Request, status: str | None = None, target_id: str | None = None,
              limit: int = 50, offset: int = 0):
    auth.require_role(request.state.token_row, auth.READ)
    con = _db()
    sql = "SELECT * FROM worker_runs WHERE 1=1"
    params: list = []
    if status:
        sql += " AND status = ?"
        params.append(status)
    if target_id:
        sql += " AND target_id = ?"
        params.append(target_id)
    total = con.execute(f"SELECT COUNT(*) AS n FROM ({sql})", params).fetchone()["n"]
    sql += " ORDER BY started_at DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    rows = con.execute(sql, tuple(params)).fetchall()
    return {"items": [serialize_run(r) for r in rows], "total": total}


@router.post("/api/runs/{id}/stop", tags=["telemetry"])
def stop_run(request: Request, id: str):
    operator = auth.require_role(request.state.token_row, auth.OPERATOR)
    con = _db()
    row = con.execute("SELECT * FROM worker_runs WHERE id = ?", (id,)).fetchone()
    if row is None:
        raise APIError(404, "not_found", f"run tidak ada: {id}")
    if row["status"] != "running":
        raise APIError(409, "not_running", f"run sudah {row['status']}")
    pgid = row["pgid"]
    if pgid:
        try:
            os.killpg(pgid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    con.execute(
        "UPDATE worker_runs SET status='killed', ended_at=?, end_reason=? WHERE id=?",
        (now_utc(), "operator_stop", id),
    )
    insert_event(con, agent_id=auth.token_name(operator), event_type="worker.killed",
                 severity="warn", payload={"run_id": id, "pgid": pgid, "reason": "operator_stop"},
                 target_id=row["target_id"], run_id=id)
    con.commit()
    return serialize_run(con.execute("SELECT * FROM worker_runs WHERE id = ?", (id,)).fetchone())


def _db():
    from controlplane.db.conn import get_conn
    return get_conn()
