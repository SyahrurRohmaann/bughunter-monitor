"""Heartbeat + timeout 15 menit (T4.4, ADD 7.3).

Liveness dari `worker_runs.last_heartbeat_at` (bukan CPU). Tanpa heartbeat
> `CP_HEARTBEAT_TIMEOUT_S` (default 900) → run `timeout` + killpg + siklus
gagal.
"""

from __future__ import annotations

import os

from controlplane.db.conn import get_conn, now_utc
from controlplane.db.queries import insert_event

DEFAULT_TIMEOUT_S = 900


def heartbeat_timeout_seconds() -> int:
    raw = os.environ.get("CP_HEARTBEAT_TIMEOUT_S", str(DEFAULT_TIMEOUT_S))
    try:
        return int(raw)
    except ValueError:
        return DEFAULT_TIMEOUT_S


def check_timeouts(timeout_s: int | None = None) -> list[str]:
    """Tandai run running tanpa heartbeat > timeout_s sebagai timeout."""
    timeout = timeout_s if timeout_s is not None else heartbeat_timeout_seconds()
    con = get_conn()
    rows = con.execute(
        "SELECT id, target_id, pgid FROM worker_runs WHERE status='running'"
        " AND (last_heartbeat_at IS NULL OR last_heartbeat_at < datetime('now', ?))",
        (f"-{timeout} seconds",),
    ).fetchall()
    timed_out = []
    for row in rows:
        if row["pgid"]:
            _killpg(row["pgid"])
        con.execute(
            "UPDATE worker_runs SET status='timeout', ended_at=?, end_reason=? WHERE id=?",
            (now_utc(), f"no heartbeat > {timeout}s", row["id"]),
        )
        insert_event(con, agent_id="orchestrator", event_type="worker.timeout", severity="error",
                     payload={"run_id": row["id"], "target_id": row["target_id"], "timeout_s": timeout},
                     target_id=row["target_id"], run_id=row["id"])
        timed_out.append(row["id"])
    con.commit()
    return timed_out


def _killpg(pgid: int) -> None:
    import os as _os
    import signal as _signal
    try:
        _os.killpg(pgid, _signal.SIGTERM)
    except ProcessLookupError:
        pass
    except AttributeError:
        # os.killpg tidak ada di platform non-POSIX (Windows dev); production = Linux (D-01).
        pass
