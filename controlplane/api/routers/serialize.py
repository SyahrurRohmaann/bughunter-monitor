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


def serialize_agent_message(row: sqlite3.Row) -> dict:
    """Row ``agent_messages`` -> objek API (04-api-spec.md §34).

    ``tool_calls`` disimpan sebagai TEXT JSON (CHECK ``json_valid``) dan
    dikembalikan sebagai array/objek; ``NULL`` tetap ``null`` sehingga klien
    membedakan "tanpa tool call" dari "array kosong".
    """
    raw_calls = row["tool_calls"]
    return {
        "run_id": row["run_id"],
        "seq": row["seq"],
        "role": row["role"],
        "content": row["content"],
        "tool_calls": json.loads(raw_calls) if raw_calls else None,
        "tool_call_id": row["tool_call_id"],
        "created_at": row["created_at"],
    }


def serialize_tool_invocation(row: sqlite3.Row) -> dict:
    """Row ``tool_invocations`` -> objek API (04-api-spec.md §35).

    ``args`` di-parse dari TEXT JSON. ``in_scope`` INTEGER 0/1 -> boolean;
    ``NULL`` (tool tanpa konsekuensi jaringan) tetap ``null`` — bukan ``false``,
    karena "tidak diperiksa" berbeda dari "diperiksa dan lolos".
    """
    in_scope = row["in_scope"]
    return {
        "run_id": row["run_id"],
        "seq": row["seq"],
        "tool_name": row["tool_name"],
        "args": json.loads(row["args"]),
        "target_host": row["target_host"],
        "in_scope": None if in_scope is None else bool(in_scope),
        "exit_code": row["exit_code"],
        "output_excerpt": row["output_excerpt"],
        "duration_ms": row["duration_ms"],
        "created_at": row["created_at"],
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
    # N20: `category` (valid/invalid/staging) hanya ada sejak migrasi 010; baris
    # dari tes/legacy tanpa kolom itu -> turunkan dari status agar serializer
    # tetap defensif tanpa mengubah kontrak lama.
    keys = row.keys()
    if "category" in keys:
        category = row["category"]
    elif row["status"] in ("valid", "submitted", "accepted"):
        category = "valid"
    elif row["status"] == "invalid":
        category = "invalid"
    else:
        category = "staging"
    base = {
        "id": row["id"],
        "target_id": row["target_id"],
        "area_id": row["area_id"],
        "title": row["title"],
        "bug_class": row["bug_class"],
        "severity": row["severity"],
        "category": category,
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
