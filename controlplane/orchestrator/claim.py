"""Klaim atomik (T4.2, ADD 7.1).

BEGIN IMMEDIATE; UPDATE targets SET status='active' ... RETURNING *; COMMIT.
Anti-starvation: ORDER BY COALESCE(last_attempt_at,'1970-01-01') ASC, created_at ASC.
"""

from __future__ import annotations

import sqlite3

from controlplane.db.conn import get_conn
from controlplane.db.queries import insert_event


def claim_next_target(agent_id: str = "orchestrator") -> sqlite3.Row | None:
    """Klaim satu target queued tertua. Return row active atau None bila kosong."""
    con = get_conn()
    con.execute("BEGIN IMMEDIATE")
    try:
        row = con.execute(
            "UPDATE targets SET status='active', last_attempt_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP"
            " WHERE id = (SELECT id FROM targets WHERE status='queued'"
            "             ORDER BY COALESCE(last_attempt_at,'1970-01-01') ASC, created_at ASC LIMIT 1)"
            " RETURNING *"
        ).fetchone()
        if row is None:
            con.rollback()
            return None
        insert_event(con, agent_id=agent_id, event_type="task.started", severity="info",
                     payload={"target_id": row["id"], "trigger": "claim"},
                     target_id=row["id"])
        con.commit()
        return row
    except sqlite3.Error:
        con.rollback()
        raise


def running_worker_count(con: sqlite3.Connection) -> int:
    return int(con.execute(
        "SELECT COUNT(*) AS n FROM worker_runs WHERE status='running' AND role='worker'"
    ).fetchone()["n"])
