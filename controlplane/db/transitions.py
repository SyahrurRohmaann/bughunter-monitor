"""Transisi state terpusat — satu-satunya jalan mengubah status (aturan keras #3).

Setiap transisi: cek legal via `state.py`, UPDATE status, INSERT event,
semua dalam SATU transaksi. Transisi ilegal → IllegalTransition → HTTP 409
+ event `warn`. Handler DILARANG menulis `UPDATE ... SET status` langsung.
"""

from __future__ import annotations

import json
import sqlite3

from controlplane.db import state as sm
from controlplane.db.conn import now_utc
from controlplane.db.queries import insert_event


class TransitionError(Exception):
    """Transisi ilegal → HTTP 409."""

    def __init__(self, entity: str, from_status: str | None, to_status: str):
        super().__init__(f"{entity}: {from_status} -> {to_status} bukan transisi legal")
        self.entity = entity
        self.from_status = from_status
        self.to_status = to_status


def _apply(
    con: sqlite3.Connection,
    *,
    table: str,
    entity: str,
    row_id: str,
    from_status: str | None,
    to_status: str,
    checker,
    actor: str,
    trigger: str,
    payload: dict | None = None,
    event_type: str = "target.status_changed",
    severity: str = "info",
    extra_sets: str = "",
    extra_params: tuple = (),
) -> sqlite3.Row:
    """Transisi legal: UPDATE status + INSERT event dalam SATU transaksi."""
    try:
        checker(from_status, to_status)
    except sm.IllegalTransition as exc:
        # Transisi ilegal → event warn (invarian API 04-api-spec.md §7.1).
        insert_event(con, agent_id=actor, event_type="target.status_changed", severity="warn",
                     payload={"error": "illegal_transition", "entity": entity,
                              "from": from_status, "to": to_status, "trigger": trigger},
                     target_id=row_id if table == "targets" else None)
        con.commit()
        raise TransitionError(entity, from_status, to_status) from exc

    # `updated_at` hanya ada di targets / target_areas / findings, bukan gate_approvals.
    cols = {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}
    sets = f"status = ?{', ' + extra_sets if extra_sets else ''}"
    params: list = [to_status, *extra_params]
    if "updated_at" in cols:
        sets += ", updated_at = ?"
        params.append(now_utc())
    con.execute(f"UPDATE {table} SET {sets} WHERE id = ?", (*params, row_id))
    row = con.execute(f"SELECT * FROM {table} WHERE id = ?", (row_id,)).fetchone()
    insert_event(con, agent_id=actor, event_type=event_type, severity=severity,
                 payload={"entity": entity, "from": from_status, "to": to_status,
                          "trigger": trigger, **(payload or {})},
                 target_id=row_id if table == "targets" else None)
    con.commit()
    return row


def transition_target(con: sqlite3.Connection, *, row_id: str, from_status: str | None,
                      to_status: str, actor: str, trigger: str,
                      payload: dict | None = None,
                      extra_sets: str = "", extra_params: tuple = ()) -> sqlite3.Row:
    return _apply(con, table="targets", entity="targets", row_id=row_id,
                  from_status=from_status, to_status=to_status, checker=sm.check_target,
                  actor=actor, trigger=trigger, payload=payload,
                  event_type="target.status_changed",
                  extra_sets=extra_sets, extra_params=extra_params)


def transition_area(con: sqlite3.Connection, *, row_id: str, from_status: str,
                    to_status: str, actor: str, trigger: str,
                    payload: dict | None = None,
                    verdict: str | None = None, blocker_reason: str | None = None) -> sqlite3.Row:
    """Transisi area 6.2. `closed` wajib verdict; `blocked` wajib blocker_reason.

    Nilai diambil dari argumen bila diberikan, otherwise dari payload (untuk
    kompatibilitas pemanggil lama), otherwise placeholder non-kosong agar CHECK
    DB terpenuhi (detail verdict/blocker ada di payload event).
    `blocked -> pending` membersihkan blocker_reason (CHECK DB).
    """
    extra_sets, extra_params = [], []
    if to_status == "closed":
        v = verdict or (payload or {}).get("verdict") or "closed-by-transition"
        extra_sets.append("verdict = ?")
        extra_params.append(v)
    if to_status == "blocked":
        b = blocker_reason or (payload or {}).get("blocker_reason") or "blocked-by-transition"
        extra_sets.append("blocker_reason = ?")
        extra_params.append(b)
    if from_status == "blocked" and to_status == "pending":
        extra_sets.append("blocker_reason = ?")
        extra_params.append(None)
    return _apply(con, table="target_areas", entity="target_areas", row_id=row_id,
                  from_status=from_status, to_status=to_status, checker=sm.check_area,
                  actor=actor, trigger=trigger, payload=payload,
                  event_type="tool.call",
                  extra_sets=", ".join(extra_sets), extra_params=tuple(extra_params))


def transition_finding(con: sqlite3.Connection, *, row_id: str, from_status: str,
                       to_status: str, actor: str, trigger: str,
                       payload: dict | None = None,
                       extra_sets: str = "", extra_params: tuple = ()) -> sqlite3.Row:
    """Transisi finding 6.3. `valid` wajib proof + raw_rr + verified_at (invarian keras).

    Bila `to_status='valid'` dan kolom proof/raw_rr sudah terisi di DB tapi
    verified_at belum, transisi ini mengisi verified_at otomatis.
    """
    if to_status == "valid":
        row = con.execute("SELECT verification_proof, raw_request_response FROM findings WHERE id = ?",
                          (row_id,)).fetchone()
        if not row or not (row["verification_proof"] or "").strip() or not (row["raw_request_response"] or "").strip():
            raise TransitionError("findings", from_status, to_status)
        extra_sets = f"{extra_sets}, verified_at = ?".lstrip(", ") if extra_sets else "verified_at = ?"
        extra_params = (*extra_params, now_utc())
    return _apply(con, table="findings", entity="findings", row_id=row_id,
                  from_status=from_status, to_status=to_status, checker=sm.check_finding,
                  actor=actor, trigger=trigger, payload=payload,
                  event_type="finding.status_changed",
                  extra_sets=extra_sets, extra_params=extra_params)


def transition_gate(con: sqlite3.Connection, *, row_id: str, from_status: str,
                    to_status: str, actor: str, trigger: str,
                    payload: dict | None = None,
                    extra_sets: str = "", extra_params: tuple = ()) -> sqlite3.Row:
    """Transisi gate 6.4: pending -> approved|rejected (final).

    `resolved_at` diisi otomatis (CHECK: status <> 'pending' ATAU resolved_at IS NOT NULL).
    """
    if from_status == "pending" and to_status in ("approved", "rejected"):
        extra_sets = f"{extra_sets}, resolved_at = ?".lstrip(", ") if extra_sets else "resolved_at = ?"
        extra_params = (*extra_params, now_utc())
    return _apply(con, table="gate_approvals", entity="gate_approvals", row_id=row_id,
                  from_status=from_status, to_status=to_status, checker=sm.check_gate,
                  actor=actor, trigger=trigger, payload=payload,
                  event_type="gate.resolved",
                  extra_sets=extra_sets, extra_params=extra_params)
