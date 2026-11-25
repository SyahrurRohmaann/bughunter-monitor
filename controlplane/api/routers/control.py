"""Router control: switches read/write (T2.6).

Nilai valid: scheduler_status ∈ active/paused; kill_switch_active ∈ 0/1;
drain_mode ∈ 0/1. `confirm:true` wajib untuk kill switch (ADD 8.2).
"""

from __future__ import annotations

import os
import signal

from fastapi import APIRouter, Request

from controlplane.api import auth
from controlplane.api.errors import APIError
from controlplane.api.schemas import SwitchIn, SwitchState
from controlplane.db.queries import insert_event
from controlplane.db.seed import get_switches

router = APIRouter()

VALID_VALUES = {
    "scheduler_status": {"active", "paused"},
    "kill_switch_active": {0, 1, "0", "1"},
    "drain_mode": {0, 1, "0", "1"},
}


def _normalize(key: str, value):
    if key == "scheduler_status":
        return str(value)
    return int(value)


@router.get("/api/control/switches", tags=["control"])
def read_switches(request: Request):
    auth.require_role(request.state.token_row, auth.READ)
    switches = get_switches()
    return SwitchState(
        scheduler_status=switches.get("scheduler_status", "active"),
        kill_switch_active=int(switches.get("kill_switch_active", "0")),
        drain_mode=int(switches.get("drain_mode", "0")),
    )


@router.post("/api/control/switch", tags=["control"])
def write_switch(request: Request, body: SwitchIn):
    operator = auth.require_role(request.state.token_row, auth.OPERATOR)
    if body.key not in VALID_VALUES:
        raise APIError(422, "invalid_switch", f"switch tidak dikenal: {body.key}")
    if body.key == "kill_switch_active" and body.confirm is not True:
        raise APIError(400, "confirm_required", "kill switch wajib `confirm:true`")
    raw = body.value
    if raw not in VALID_VALUES[body.key]:
        raise APIError(422, "invalid_value", f"nilai tidak valid untuk {body.key}: {raw!r}")
    value = _normalize(body.key, raw)
    con = _db()
    con.execute("UPDATE runtime_switches SET value = ?, updated_at = ? WHERE key = ?",
                (str(value), _now(), body.key))
    killed: list[str] = []
    if body.key == "kill_switch_active" and value == 1:
        # US-04: kill switch harus benar-benar menghentikan eksekusi, bukan
        # sekadar pagar anti-spawn. Pola sama dengan `runs.py:stop_run`
        # (aturan keras #2: mati lewat os.killpg).
        killed = _kill_running_runs(con, actor=auth.token_name(operator))
    insert_event(con, agent_id=auth.token_name(operator), event_type="switch.changed",
                 severity="critical" if body.key == "kill_switch_active" and value == 1 else "info",
                 payload={"key": body.key, "value": value, "confirm": body.confirm,
                          "killed_run_ids": killed})
    con.commit()
    return read_switches(request)


def _kill_running_runs(con, *, actor: str) -> list[str]:
    """Bunuh semua run `running` via killpg, tandai `killed` + event per run.

    ``pgid`` NULL (spawn belum selesai) tetap ditandai ``killed`` — switch
    menghentikan pekerjaan — tetapi tidak ada grup proses untuk disinyal.
    ``ProcessLookupError`` berarti proses sudah mati: bukan kegagalan.
    """
    rows = con.execute(
        "SELECT id, target_id, pgid FROM worker_runs WHERE status = 'running'").fetchall()
    killed: list[str] = []
    for row in rows:
        pgid = row["pgid"]
        if pgid:
            try:
                os.killpg(pgid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            except AttributeError:
                # os.killpg tidak ada di platform non-POSIX (Windows dev);
                # production = Linux (D-01). Jangan crash, tetap tandai killed.
                pass
        con.execute(
            "UPDATE worker_runs SET status='killed', ended_at=?, end_reason=? WHERE id=?",
            (_now(), "kill_switch", row["id"]),
        )
        insert_event(con, agent_id=actor, event_type="worker.killed", severity="warn",
                     payload={"run_id": row["id"], "pgid": pgid, "reason": "kill_switch"},
                     target_id=row["target_id"], run_id=row["id"])
        killed.append(row["id"])
    return killed


def _db():
    from controlplane.db.conn import get_conn
    return get_conn()


def _now():
    from controlplane.db.conn import now_utc
    return now_utc()
