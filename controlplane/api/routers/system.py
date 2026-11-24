"""Router system: GET /healthz publik (T2.3).

Respons tanpa token = status/db/orchestrator/version minimal.
"""

from __future__ import annotations

from fastapi import APIRouter

from controlplane import __version__
from controlplane.db.conn import get_conn

router = APIRouter()


@router.get("/healthz", tags=["system"])
def healthz():
    con = get_conn()
    try:
        con.execute("SELECT 1")
        db = "ok"
    except Exception as exc:  # pragma: no cover
        db = f"error: {exc}"
    try:
        orchestrator = _orchestrator_state(con)
    except Exception:  # pragma: no cover
        orchestrator = {"state": "unknown", "pid": None, "workers": []}
    return {
        "status": "ok" if db == "ok" else "degraded",
        "db": db,
        "orchestrator": orchestrator,
        "version": __version__,
    }


def _orchestrator_state(con) -> dict:
    workers = [
        {"run_id": r["id"], "target_id": r["target_id"], "pid": r["pid"], "pgid": r["pgid"]}
        for r in con.execute(
            "SELECT id, target_id, pid, pgid FROM worker_runs WHERE status='running'"
        ).fetchall()
    ]
    return {"state": "active" if workers else "idle", "pid": _pid(), "workers": workers}


def _pid() -> int:
    import os
    return os.getpid()
