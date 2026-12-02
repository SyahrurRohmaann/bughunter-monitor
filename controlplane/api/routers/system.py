"""Router system: GET /healthz publik (T2.3).

Respons tanpa token = status/db/orchestrator/version minimal.
"""

from __future__ import annotations

import os

from fastapi import APIRouter

from controlplane import __version__
from controlplane.db.conn import get_conn

router = APIRouter()

HEARTBEAT_STALE_S = int(os.environ.get("CP_ORCH_STALE_S", "30"))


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
    hb_pid, hb_age = _heartbeat(con)
    if hb_pid is None:
        state, pid = "unknown", None
    elif hb_age is None or hb_age > HEARTBEAT_STALE_S:
        state, pid = "stale", hb_pid
    else:
        state = "active"
        pid = hb_pid
    return {"state": state, "pid": pid, "workers": workers}


def _heartbeat(con) -> tuple[int | None, int | None]:
    """Baca `orchestrator_heartbeat` dari runtime_switches.

    Return (pid, umur-detik). Umur dihitung di sisi DB (datetime('now') saat
    penulisan) sehingga tidak rentan selisih jam antara proses orchestrator
    dan proses API.
    """
    row = con.execute(
        "SELECT value, (strftime('%s','now') - strftime('%s', updated_at)) AS age"
        " FROM runtime_switches WHERE key='orchestrator_heartbeat'"
    ).fetchone()
    if row is None:
        return None, None
    pid = None
    raw = row["value"] or ""
    if raw.startswith("pid="):
        try:
            pid = int(raw[4:])
        except ValueError:
            pid = None
    age = row["age"] if row["age"] is not None else None
    return pid, age


def _pid() -> int:
    import os
    return os.getpid()
