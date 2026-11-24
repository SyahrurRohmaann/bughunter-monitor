"""Gate auto-reject 10 menit (T3.5, D-15).

Gate pending > `CP_GATE_TIMEOUT_S` (default 600) jadi `rejected` + event
`gate.resolved` dengan alasan timeout. Dijalankan orchestrator per tick.
"""

from __future__ import annotations

import os
import sqlite3

from controlplane.db.conn import get_conn, now_utc
from controlplane.db.queries import insert_event
from controlplane.db.transitions import transition_gate

DEFAULT_TIMEOUT_S = 600


def gate_timeout_seconds() -> int:
    raw = os.environ.get("CP_GATE_TIMEOUT_S", str(DEFAULT_TIMEOUT_S))
    try:
        return int(raw)
    except ValueError:
        return DEFAULT_TIMEOUT_S


def auto_reject_stale_gates(timeout_s: int | None = None) -> list[str]:
    """Reject semua gate pending lebih tua dari timeout_s. Return id yang di-reject."""
    timeout = timeout_s if timeout_s is not None else gate_timeout_seconds()
    con = get_conn()
    cutoff = f"-{timeout} seconds"
    rows = con.execute(
        "SELECT id, target_id, gate_name FROM gate_approvals"
        " WHERE status = 'pending' AND created_at < datetime('now', ?)",
        (cutoff,),
    ).fetchall()
    rejected: list[str] = []
    for row in rows:
        transition_gate(con, row_id=row["id"], from_status="pending", to_status="rejected",
                        actor="orchestrator", trigger="gate_timeout",
                        payload={"reason": f"pending > {timeout}s", "gate_name": row["gate_name"]})
        insert_event(con, agent_id="orchestrator", event_type="gate.resolved", severity="warn",
                     payload={"approval_id": row["id"], "decision": "rejected",
                              "reason": "timeout", "gate_name": row["gate_name"]},
                     target_id=row["target_id"])
        rejected.append(row["id"])
    con.commit()
    return rejected
