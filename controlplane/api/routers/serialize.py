"""Shared serialization helpers untuk router."""

from __future__ import annotations

import json
import sqlite3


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


def serialize_area(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "target_id": row["target_id"],
        "scope": row["scope"],
        "bug_classes": json.loads(row["bug_classes"]),
        "status": row["status"],
        "blocker_reason": row["blocker_reason"],
        "verdict": row["verdict"],
        "updated_at": row["updated_at"],
    }


def serialize_gate(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "target_id": row["target_id"],
        "gate_name": row["gate_name"],
        "required_action": row["required_action"],
        "status": row["status"],
        "context_data": json.loads(row["context_data"]) if row["context_data"] else None,
        "resolution_data": json.loads(row["resolution_data"]) if row["resolution_data"] else None,
        "created_at": row["created_at"],
        "resolved_at": row["resolved_at"],
    }


def serialize_finding(row: sqlite3.Row, full: bool = False) -> dict:
    base = {
        "id": row["id"],
        "target_id": row["target_id"],
        "area_id": row["area_id"],
        "title": row["title"],
        "bug_class": row["bug_class"],
        "severity": row["severity"],
        "status": row["status"],
        "created_at": row["created_at"],
        "verified_at": row["verified_at"],
    }
    if full:
        base.update({
            "poc_markdown": row["poc_markdown"],
            "raw_request_response": row["raw_request_response"],
            "verification_proof": row["verification_proof"],
        })
    return base
