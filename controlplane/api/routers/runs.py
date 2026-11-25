"""Router runs: list + stop (T2.7).

Stop memicu killpg; run `killed` (aturan keras #2: mati lewat os.killpg).
"""

from __future__ import annotations

import os
import signal

from fastapi import APIRouter, Request

from controlplane.api import auth
from controlplane.api.errors import APIError
from controlplane.api.routers.serialize import (
    serialize_agent_message,
    serialize_run,
    serialize_tool_invocation,
)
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


MAX_LIMIT = 200


@router.get("/api/runs/{id}/messages", tags=["telemetry"])
def list_run_messages(request: Request, id: str, after_seq: int = -1, limit: int = 50):
    """Transkrip agent satu run (04-api-spec.md §34).

    ``after_seq`` default -1 sehingga pemanggil tanpa parameter mendapat semua
    pesan dari awal. ``limit`` dipotong ke 200 agar satu panggilan tidak bisa
    menarik transkrip raksasa; klien mem-paginasi dengan ``next_seq``.
    """
    auth.require_role(request.state.token_row, auth.READ)
    con = _db()
    if con.execute("SELECT 1 FROM worker_runs WHERE id = ?", (id,)).fetchone() is None:
        raise APIError(404, "not_found", f"run tidak ada: {id}")

    rows = con.execute(
        "SELECT * FROM agent_messages WHERE run_id = ? AND seq > ? ORDER BY seq ASC LIMIT ?",
        (id, after_seq, min(limit, MAX_LIMIT)),
    ).fetchall()
    items = [serialize_agent_message(r) for r in rows]
    next_seq = items[-1]["seq"] + 1 if items else after_seq + 1
    return {"items": items, "next_seq": next_seq}


@router.get("/api/runs/{id}/tools", tags=["telemetry"])
def list_run_tools(request: Request, id: str, limit: int = 50, offset: int = 0):
    """Riwayat eksekusi tool satu run (04-api-spec.md §35), urut ``seq`` naik."""
    auth.require_role(request.state.token_row, auth.READ)
    con = _db()
    if con.execute("SELECT 1 FROM worker_runs WHERE id = ?", (id,)).fetchone() is None:
        raise APIError(404, "not_found", f"run tidak ada: {id}")

    total = con.execute(
        "SELECT COUNT(*) AS n FROM tool_invocations WHERE run_id = ?", (id,)
    ).fetchone()["n"]
    rows = con.execute(
        "SELECT * FROM tool_invocations WHERE run_id = ? ORDER BY seq ASC LIMIT ? OFFSET ?",
        (id, min(limit, MAX_LIMIT), offset),
    ).fetchall()
    return {"items": [serialize_tool_invocation(r) for r in rows], "total": int(total)}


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
