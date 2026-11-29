"""Query helper bersama (T1.1–T2.8) — semua akses DB lewat modul ini."""

from __future__ import annotations

import json
import sqlite3

from controlplane.db.conn import now_utc
from controlplane.db.registry import is_event_type


def insert_event(
    con: sqlite3.Connection,
    *,
    agent_id: str,
    event_type: str,
    payload: dict,
    target_id: str | None = None,
    run_id: str | None = None,
    severity: str = "info",
) -> int:
    """Append-only ingest event. event_type wajib terdaftar di registry.

    Payload diredaksi SEBELUM ditulis: ``pipeline_events`` append-only (aturan
    keras #8), jadi rahasia yang masuk ke sana permanen. Satu gerbang di sini
    menutup semua penulis (API telemetry, orchestrator, agent, transisi state).
    """
    if not is_event_type(event_type):
        raise ValueError(f"event_type tidak terdaftar di registry: {event_type}")
    # Import lokal: lapisan db tidak mengimpor paket api saat module load.
    from controlplane.api.redact import redact_payload

    payload = redact_payload(payload)
    cur = con.execute(
        "INSERT INTO pipeline_events (target_id, run_id, agent_id, event_type, severity, payload)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (target_id, run_id, agent_id, event_type, severity, json.dumps(payload, ensure_ascii=False)),
    )
    return int(cur.lastrowid)


def get_target(con: sqlite3.Connection, target_id: str) -> sqlite3.Row | None:
    return con.execute("SELECT * FROM targets WHERE id = ?", (target_id,)).fetchone()


def target_progress(con: sqlite3.Connection, target_id: str) -> tuple[int, int]:
    """(areas_total, areas_closed) — hanya closed yang dihitung (US-02)."""
    row = con.execute(
        "SELECT COUNT(*) AS total,"
        " SUM(CASE WHEN status = 'closed' THEN 1 ELSE 0 END) AS closed"
        " FROM target_areas WHERE target_id = ?",
        (target_id,),
    ).fetchone()
    total = int(row["total"] or 0)
    closed = int(row["closed"] or 0)
    return total, closed


def pending_gate(con: sqlite3.Connection, target_id: str) -> sqlite3.Row | None:
    return con.execute(
        "SELECT * FROM gate_approvals WHERE target_id = ? AND status = 'pending' LIMIT 1",
        (target_id,),
    ).fetchone()


def serialize_target(row: sqlite3.Row, con: sqlite3.Connection) -> dict:
    """Row targets -> objek Target API (04-api-spec.md §3)."""
    total, closed = target_progress(con, row["id"])
    gate = pending_gate(con, row["id"])
    progress = round(closed * 100 / total, 2) if total else 0.0
    return {
        "id": row["id"],
        "program_name": row["program_name"],
        "platform": row["platform"],
        "asset_type": row["asset_type"],
        "primary_host": row["primary_host"],
        "in_scope_hosts": json.loads(row["in_scope_hosts"]),
        "status": row["status"],
        "login_required": bool(row["login_required"]),
        "login_gate_note": row["login_gate_note"],
        "attempt_count": row["attempt_count"],
        "max_attempts": row["max_attempts"],
        "last_attempt_at": row["last_attempt_at"],
        "quarantine_reason": row["quarantine_reason"],
        "quarantined_at": row["quarantined_at"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "priority": row["priority"] if "priority" in row.keys() else 100,
        "areas_total": total,
        "areas_closed": closed,
        "progress_pct": progress,
        "pending_gate_id": gate["id"] if gate else None,
    }


def serialize_event(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "target_id": row["target_id"],
        "agent_id": row["agent_id"],
        "run_id": row["run_id"],
        "event_type": row["event_type"],
        "severity": row["severity"],
        "payload": json.loads(row["payload"]),
        "created_at": row["created_at"],
    }


def serialize_run(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "target_id": row["target_id"],
        "role": row["role"],
        "pid": row["pid"],
        "pgid": row["pgid"],
        "status": row["status"],
        "exit_code": row["exit_code"],
        "started_at": row["started_at"],
        "last_heartbeat_at": row["last_heartbeat_at"],
        "ended_at": row["ended_at"],
        "end_reason": row["end_reason"],
    }


def touch_updated(con: sqlite3.Connection, target_id: str) -> None:
    con.execute("UPDATE targets SET updated_at = ? WHERE id = ?", (now_utc(), target_id))
