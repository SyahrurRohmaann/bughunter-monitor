"""Tes transisi state via API (T3.1/T3.2 DoD): ilegal → 409 + event warn.

Setiap tes pakai DB SQLite fresh di tmp_path (monkeypatch conn.DB_PATH),
sehingga nama token boleh sama antar tes.
"""


import pytest
from fastapi.testclient import TestClient

import controlplane.db.conn as conn_mod
from controlplane.api import auth
from controlplane.db import migrate as migrate_mod
from controlplane.db.seed import seed_switches


@pytest.fixture()
def fresh(tmp_path, monkeypatch):
    path = tmp_path / "control_m3.db"
    monkeypatch.setattr(conn_mod, "DB_PATH", str(path))
    conn_mod._local.con = None
    migrate_mod.migrate()
    seed_switches()
    return path


@pytest.fixture()
def client(fresh):
    # import ulang app agar boot() memakai DB_PATH baru (modul main sudah diimport;
    # boot() dipanggil saat import, jadi kita panggil create_app() lagi di sini).
    from controlplane.api.main import create_app
    return TestClient(create_app())


def _operator(client):
    token, _ = auth.create_token("op", "operator")
    return token, {"Authorization": f"Bearer {token}"}


def _worker(client):
    token, _ = auth.create_token("wk", "worker")
    return token, {"Authorization": f"Bearer {token}"}


def _verifier(client):
    token, _ = auth.create_token("vf", "verifier")
    return token, {"Authorization": f"Bearer {token}"}


def _make_target(client, headers, target_id="t1"):
    r = client.post("/api/targets", json={
        "id": target_id, "program_name": "P", "platform": "vdp", "asset_type": "web",
        "primary_host": "h.example", "in_scope_hosts": ["*.example.com"],
    }, headers=headers)
    assert r.status_code == 201, r.text
    return target_id


def _set_status(target_id, status):
    con = conn_mod.get_conn()
    con.execute("UPDATE targets SET status=? WHERE id=?", (status, target_id))
    con.commit()
    return con


# --- 6.1 targets: ilegal → 409 + event warn ---------------------------------

def test_illegal_transition_409_plus_warn_event(client):
    token, headers = _operator(client)
    _make_target(client, headers, "t1")
    con = _set_status("t1", "completed")

    from controlplane.db import transitions as tr
    from controlplane.db.transitions import TransitionError
    with pytest.raises(TransitionError):
        tr.transition_target(con, row_id="t1", from_status="completed", to_status="active",
                             actor=f"operator:{token[:6]}", trigger="illegal")
    warns = con.execute(
        "SELECT COUNT(*) AS n FROM pipeline_events WHERE severity='warn'"
        " AND payload LIKE '%illegal_transition%'"
    ).fetchone()["n"]
    assert warns >= 1


# --- 6.4 gate: duplicate pending → 409; approved/rejected final -------------

def test_gate_duplicate_pending_409(client):
    _, op_h = _operator(client)
    _, wk_h = _worker(client)
    _make_target(client, op_h, "tg")
    _set_status("tg", "active")
    r1 = client.post("/api/gate/approvals", json={
        "target_id": "tg", "gate_name": "registration_captcha",
        "required_action": "manual_token_input",
    }, headers=wk_h)
    assert r1.status_code == 201, r1.text
    r2 = client.post("/api/gate/approvals", json={
        "target_id": "tg", "gate_name": "registration_captcha",
        "required_action": "manual_token_input",
    }, headers=wk_h)
    assert r2.status_code == 409, r2.text


def test_gate_resolve_approved_and_rejected(client):
    _, op_h = _operator(client)
    _, wk_h = _worker(client)
    con = conn_mod.get_conn()

    _make_target(client, op_h, "g1")
    _set_status("g1", "active")
    r = client.post("/api/gate/approvals", json={
        "target_id": "g1", "gate_name": "scope_expansion", "required_action": "approve_scope",
    }, headers=wk_h)
    assert r.status_code == 201
    aid = r.json()["id"]
    assert con.execute("SELECT status FROM targets WHERE id='g1'").fetchone()[0] == "blocked"

    rr = client.post(f"/api/gate/approvals/{aid}/resolve", json={"decision": "approved"}, headers=op_h)
    assert rr.status_code == 200, rr.text
    assert rr.json()["status"] == "approved"
    assert con.execute("SELECT status FROM targets WHERE id='g1'").fetchone()[0] == "queued"

    rr2 = client.post(f"/api/gate/approvals/{aid}/resolve", json={"decision": "rejected"}, headers=op_h)
    assert rr2.status_code == 409  # final

    _make_target(client, op_h, "g2")
    _set_status("g2", "active")
    r = client.post("/api/gate/approvals", json={
        "target_id": "g2", "gate_name": "exploit_verification", "required_action": "confirm_poc",
    }, headers=wk_h)
    aid2 = r.json()["id"]
    rr = client.post(f"/api/gate/approvals/{aid2}/resolve", json={"decision": "rejected"}, headers=op_h)
    assert rr.status_code == 200
    assert con.execute("SELECT status FROM targets WHERE id='g2'").fetchone()[0] == "quarantined"


# --- 6.2 areas: closed tanpa verdict → 409; blocked tanpa reason → 422 ------

def test_area_closed_requires_verdict(client):
    _, op_h = _operator(client)
    _, wk_h = _worker(client)
    _make_target(client, op_h, "ta")
    r = client.post("/api/targets/ta/areas", json={
        "id": "ta:*.example.com", "scope": "*.example.com", "bug_classes": ["idor"],
    }, headers=wk_h)
    assert r.status_code == 201, r.text
    area_id = r.json()["id"]

    r = client.patch(f"/api/areas/{area_id}", json={"status": "closed"}, headers=wk_h)
    assert r.status_code == 409, r.text
    r = client.patch(f"/api/areas/{area_id}", json={"status": "blocked"}, headers=wk_h)
    assert r.status_code == 422, r.text
    r = client.patch(f"/api/areas/{area_id}", json={"status": "probed"}, headers=wk_h)
    assert r.status_code == 200, r.text


# --- 6.3 findings: valid tanpa proof → 409; verified_at otomatis ------------

def test_finding_valid_requires_proof(client):
    _, op_h = _operator(client)
    _, wk_h = _worker(client)
    _, vf_h = _verifier(client)

    _make_target(client, op_h, "tf")
    r = client.post("/api/findings/ingest", json={
        "target_id": "tf", "title": "IDOR", "bug_class": "idor", "severity": "high",
        "poc_markdown": "langkah", "raw_request_response": "GET / HTTP/1.1",
    }, headers=wk_h)
    assert r.status_code == 201, r.text
    fid = r.json()["id"]
    assert r.json()["status"] == "draft"

    r = client.patch(f"/api/findings/{fid}/status", json={"status": "verifying"}, headers=vf_h)
    assert r.status_code == 200, r.text

    r = client.patch(f"/api/findings/{fid}/status", json={"status": "valid"}, headers=vf_h)
    assert r.status_code == 409, r.text  # tanpa proof

    r = client.patch(f"/api/findings/{fid}/status",
                     json={"status": "valid", "verification_proof": "replay ok"}, headers=vf_h)
    assert r.status_code == 200, r.text
    assert r.json()["verified_at"] is not None

    r = client.patch(f"/api/findings/{fid}/status", json={"status": "submitted"}, headers=vf_h)
    assert r.status_code == 403  # submitted hanya operator
    r = client.patch(f"/api/findings/{fid}/status", json={"status": "submitted"}, headers=op_h)
    assert r.status_code == 200, r.text


# --- gate/check allow/hold/deny (T3.6) ---------------------------------------

def test_gate_check_allow_hold_deny(client):
    _, wk_h = _worker(client)
    _, op_h = _operator(client)
    _make_target(client, op_h, "tc")
    r = client.get("/api/gate/check/tc", headers=wk_h)
    assert r.status_code == 200
    assert r.json()["decision"] == "allow"

    r = client.post("/api/control/switch", json={"key": "scheduler_status", "value": "paused", "confirm": False},
                    headers=op_h)
    assert r.status_code == 200, r.text
    r = client.get("/api/gate/check/tc", headers=wk_h)
    assert r.json()["decision"] == "hold"

    r = client.post("/api/control/switch", json={"key": "kill_switch_active", "value": 1, "confirm": True},
                    headers=op_h)
    assert r.status_code == 200
    r = client.get("/api/gate/check/tc", headers=wk_h)
    assert r.json()["decision"] == "deny"

    # kill switch tanpa confirm → 400
    client.post("/api/control/switch", json={"key": "kill_switch_active", "value": 0, "confirm": False},
                headers=op_h)
    r = client.post("/api/control/switch", json={"key": "kill_switch_active", "value": 0, "confirm": False},
                    headers=op_h)
    assert r.status_code == 400, r.text

# --- N20: kategori vs status siklus hidup ------------------------------------

def test_finding_category_terpisah_dari_status(client):
    _, op_h = _operator(client)
    _, wk_h = _worker(client)
    _, vf_h = _verifier(client)
    _make_target(client, op_h, "tcat")
    r = client.post("/api/findings/ingest", json={
        "target_id": "tcat", "title": "XSS", "bug_class": "xss", "severity": "medium",
        "poc_markdown": "langkah", "raw_request_response": "GET / HTTP/1.1",
    }, headers=wk_h)
    assert r.status_code == 201, r.text
    fid = r.json()["id"]
    assert r.json()["category"] == "staging"
    client.patch(f"/api/findings/{fid}/status", json={"status": "verifying"}, headers=vf_h)
    r = client.patch(f"/api/findings/{fid}/status",
                     json={"status": "valid", "verification_proof": "ok"}, headers=vf_h)
    assert r.status_code == 200, r.text
    assert r.json()["category"] == "valid"
    client.patch(f"/api/findings/{fid}/status", json={"status": "submitted"}, headers=op_h)

    # Kategori bisa diubah tanpa memindah status (status tetap submitted).
    r = client.patch(f"/api/findings/{fid}/status",
                     json={"status": "submitted", "category": "staging"}, headers=op_h)
    assert r.status_code == 200, r.text
    assert r.json()["category"] == "staging"
    assert r.json()["status"] == "submitted"


def test_finding_status_accepted_duplicate_apr_operator(client):
    _, op_h = _operator(client)
    _, wk_h = _worker(client)
    _, vf_h = _verifier(client)
    _make_target(client, op_h, "tlife")
    r = client.post("/api/findings/ingest", json={
        "target_id": "tlife", "title": "SSRF", "bug_class": "ssrf", "severity": "high",
        "poc_markdown": "p", "raw_request_response": "GET / HTTP/1.1",
    }, headers=wk_h)
    fid = r.json()["id"]
    client.patch(f"/api/findings/{fid}/status", json={"status": "verifying"}, headers=vf_h)
    client.patch(f"/api/findings/{fid}/status",
                 json={"status": "valid", "verification_proof": "ok"}, headers=vf_h)
    client.patch(f"/api/findings/{fid}/status", json={"status": "submitted"}, headers=op_h)

    # accepted hanya operator
    r = client.patch(f"/api/findings/{fid}/status", json={"status": "accepted"}, headers=vf_h)
    assert r.status_code == 403, r.text
    r = client.patch(f"/api/findings/{fid}/status", json={"status": "accepted"}, headers=op_h)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "accepted"

    # accepted -> duplicate
    r = client.patch(f"/api/findings/{fid}/status", json={"status": "duplicate"}, headers=op_h)
    assert r.status_code == 200, r.text

    # transisi ilegal: duplicate -> accepted ditolak
    r = client.patch(f"/api/findings/{fid}/status", json={"status": "accepted"}, headers=op_h)
    assert r.status_code == 409, r.text
