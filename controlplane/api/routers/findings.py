"""Router findings: ingest + status + list/detail (T5.1, T5.2).

Invarian 6.3: `valid` hanya oleh verifier/operator dan hanya bila
`verification_proof` + `raw_request_response` tidak kosong; `verified_at`
otomatis; `invalid` → `verifying` hanya operator.
"""

from __future__ import annotations

import json
import sqlite3
import uuid

from fastapi import APIRouter, Request

from controlplane.api import auth
from controlplane.api.errors import APIError
from controlplane.api.redact import redact_text
from controlplane.api.routers.serialize import serialize_finding
from controlplane.api.schemas import FindingIngestIn, FindingStatusUpdate
from controlplane.db.conn import now_utc
from controlplane.db.queries import insert_event

router = APIRouter()


@router.get("/api/findings", tags=["findings"])
def list_findings(request: Request, target_id: str | None = None, bug_class: str | None = None,
                  severity: str | None = None, status: str | None = None,
                  category: str | None = None,
                  limit: int = 50, offset: int = 0):
    auth.require_role(request.state.token_row, auth.READ)
    con = _db()
    sql = "SELECT * FROM findings WHERE 1=1"
    params: list = []
    for col, val in (("target_id", target_id), ("bug_class", bug_class),
                     ("severity", severity), ("status", status),
                     ("category", category)):
        if val:
            sql += f" AND {col} = ?"
            params.append(val)
    total = con.execute(f"SELECT COUNT(*) AS n FROM ({sql})", params).fetchone()["n"]
    sql += " ORDER BY created_at DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    rows = con.execute(sql, tuple(params)).fetchall()
    return {"items": [serialize_finding(r) for r in rows], "total": total}


@router.get("/api/findings/{id}", tags=["findings"])
def get_finding(request: Request, id: str):
    auth.require_role(request.state.token_row, auth.READ)
    con = _db()
    row = con.execute("SELECT * FROM findings WHERE id = ?", (id,)).fetchone()
    if row is None:
        raise APIError(404, "not_found", f"finding tidak ada: {id}")
    return serialize_finding(row, full=True)


@router.post("/api/findings/ingest", tags=["findings"], status_code=201)
def ingest_finding(request: Request, body: FindingIngestIn):
    worker = auth.require_role(request.state.token_row, auth.WORKER)
    con = _db()
    if con.execute("SELECT 1 FROM targets WHERE id = ?", (body.target_id,)).fetchone() is None:
        raise APIError(422, "unknown_target", f"target tidak ada: {body.target_id}")
    finding_id = str(uuid.uuid4())
    raw_rr = redact_text(body.raw_request_response) if body.raw_request_response else None
    poc = redact_text(body.poc_markdown)
    if body.dedup_key:
        dupe = con.execute(
            "SELECT id FROM findings WHERE target_id = ? AND bug_class = ? AND dedup_key = ?",
            (body.target_id, body.bug_class, body.dedup_key)).fetchone()
        if dupe is not None:
            raise APIError(409, "duplicate_finding",
                           f"finding duplikat dari {dupe['id']} (dedup_key sama, bug_class sama)")
    try:
        con.execute(
            "INSERT INTO findings (id, target_id, area_id, title, bug_class, severity,"
            " poc_markdown, raw_request_response, dedup_key) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (finding_id, body.target_id, body.area_id, body.title, body.bug_class,
             body.severity, poc, raw_rr, body.dedup_key),
        )
    except sqlite3.IntegrityError as exc:
        raise APIError(422, "invalid_finding", str(exc)) from exc
    insert_event(con, agent_id=worker["name"], event_type="finding.created", severity="info",
                 payload={"finding_id": finding_id, "title": body.title,
                          "bug_class": body.bug_class, "severity": body.severity},
                 target_id=body.target_id)
    con.commit()
    return serialize_finding(
        con.execute("SELECT * FROM findings WHERE id = ?", (finding_id,)).fetchone(), full=True)


@router.patch("/api/findings/{id}/status", tags=["findings"])
def update_finding_status(request: Request, id: str, body: FindingStatusUpdate):
    actor = auth.require_role(request.state.token_row, auth.VERIFIER | auth.OPERATOR)
    role = actor["role"]
    con = _db()
    row = con.execute("SELECT * FROM findings WHERE id = ?", (id,)).fetchone()
    if row is None:
        raise APIError(404, "not_found", f"finding tidak ada: {id}")
    # Invarian 6.3: valid hanya verifier/operator + proof + raw_rr tidak kosong.
    if body.status == "valid":
        if role not in ("verifier", "operator"):
            raise APIError(403, "role_insufficient", "`valid` hanya untuk verifier/operator")
        proof = (body.verification_proof or "").strip() or (row["verification_proof"] or "")
        raw = (row["raw_request_response"] or "").strip()
        if not proof or not raw:
            raise APIError(409, "missing_proof",
                           "`valid` wajib `verification_proof` + `raw_request_response` tidak kosong")
        body.verification_proof = proof
    if body.status == "submitted" and role != "operator":
        raise APIError(403, "role_insufficient", "`submitted` hanya untuk operator")
    if body.status in ("accepted", "duplicate", "out_of_scope") and role != "operator":
        raise APIError(403, "role_insufficient", f"`{body.status}` hanya untuk operator")
    if row["status"] == "invalid" and body.status == "verifying" and role != "operator":
        raise APIError(403, "role_insufficient", "`invalid` → `verifying` hanya operator (reopen)")
    if row["status"] in ("duplicate", "out_of_scope") and body.status == "verifying" \
            and role != "operator":
        raise APIError(403, "role_insufficient", "reopen laporan hanya operator")
    if row["status"] == body.status and (body.category is None
                                         or body.category == row["category"]):
        raise APIError(409, "no_change", f"finding sudah {body.status}")

    # N20: transisi status lewat state machine terpusat (aturan keras #3), bukan
    # UPDATE langsung. `category` (kategori validitas) ditulis terpisah agar
    # operator bisa memutuskan valid/invalid tanpa memindah siklus laporan.
    from controlplane.db import state as sm
    from controlplane.db.transitions import transition_finding

    if body.status != row["status"]:
        try:
            sm.check_finding(row["status"], body.status)
        except sm.IllegalTransition as exc:
            raise APIError(409, "illegal_transition", str(exc)) from exc

    sets = []
    params: list = []
    # Kategori mengikuti transisi validasi otomatis (kecuali pemanggil memberi
    # category eksplisit): valid -> valid, invalid -> invalid.
    target_category = body.category
    if target_category is None:
        if body.status == "valid":
            target_category = "valid"
        elif body.status == "invalid":
            target_category = "invalid"
    if target_category is not None and target_category != row["category"]:
        sets.append("category = ?")
        params.append(target_category)
    if body.verification_proof is not None:
        sets.append("verification_proof = ?")
        params.append(body.verification_proof)
    if body.status == "valid":
        sets.append("verified_at = ?")
        params.append(now_utc())
    if sets:
        params.append(id)
        con.execute(f"UPDATE findings SET {', '.join(sets)} WHERE id = ?", tuple(params))
    if body.status != row["status"]:
        # transition_finding menulis status + event dalam transaksi yang sama.
        transition_finding(con, row_id=id, from_status=row["status"],
                           to_status=body.status,
                           actor=actor["name"], trigger=f"operator_{body.status}",
                           payload={"finding_id": id, "to": body.status,
                                    "category": target_category or row["category"]})
    else:
        insert_event(con, agent_id=actor["name"], event_type="finding.status_changed",
                     severity="info",
                     payload={"finding_id": id, "from": row["status"],
                              "to": body.status,
                              "category": body.category or row["category"]},
                     target_id=row["target_id"])
    con.commit()
    return serialize_finding(
        con.execute("SELECT * FROM findings WHERE id = ?", (id,)).fetchone(), full=True)


def _db():
    from controlplane.db.conn import get_conn
    return get_conn()


def _json(obj):
    return json.dumps(obj, ensure_ascii=False) if obj is not None else None
