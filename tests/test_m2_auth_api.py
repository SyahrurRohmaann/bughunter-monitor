"""Tes auth per peran (T2.2 DoD): 401 tanpa token, 403 role salah, 401 token dicabut.

Setiap tes pakai DB SQLite fresh di tmp_path.
"""

import pytest
from fastapi.testclient import TestClient

import controlplane.db.conn as conn_mod
from controlplane.api import auth
from controlplane.db import migrate as migrate_mod
from controlplane.db.seed import seed_switches


@pytest.fixture()
def client(tmp_path, monkeypatch):
    path = tmp_path / "control_m2.db"
    monkeypatch.setattr(conn_mod, "DB_PATH", str(path))
    conn_mod._local.con = None
    migrate_mod.migrate()
    seed_switches()
    from controlplane.api.main import create_app
    return TestClient(create_app())


def _token(client, name, role):
    token, row = auth.create_token(name, role)
    return token, {"Authorization": f"Bearer {token}"}


def test_401_tanpa_token(client):
    r = client.get("/api/targets")
    assert r.status_code == 401, r.text
    assert r.json()["error"]["code"] == "unauthorized"


def test_403_role_salah(client):
    token, headers = _token(client, "viewer1", "viewer")
    # id wajib lolos pola slug (min 2 char) agar role check yang menentukan, bukan 422.
    r = client.post("/api/targets", json={
        "id": "xy", "program_name": "P", "platform": "vdp", "asset_type": "web",
        "primary_host": "h.example", "in_scope_hosts": [],
    }, headers=headers)
    # viewer boleh buat target? tidak — POST /api/targets butuh operator.
    # Bila 201 berarti role check tidak jalan (bug); 403 diharapkan.
    assert r.status_code == 403, f"viewer harus 403, dapat {r.status_code}: {r.text}"


def test_401_token_dicabut(client):
    token, row = auth.create_token("victim", "viewer")
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/targets", headers=headers).status_code == 200
    auth.revoke_token(row["id"])
    r = client.get("/api/targets", headers=headers)
    assert r.status_code == 401, r.text


def test_operator_dapat_buat_target(client):
    token, headers = _token(client, "op1", "operator")
    r = client.post("/api/targets", json={
        "id": "todoist", "program_name": "Todoist", "platform": "hackerone",
        "asset_type": "web", "primary_host": "app.todoist.com",
        "in_scope_hosts": ["*.todoist.com"], "max_attempts": 3,
    }, headers=headers)
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["status"] == "queued"
    assert data["attempt_count"] == 0
    assert data["areas_total"] == 0

    duplikat = client.post("/api/targets", json={
        "id": "todoist", "program_name": "Todoist", "platform": "hackerone",
        "asset_type": "web", "primary_host": "app.todoist.com",
        "in_scope_hosts": ["*.todoist.com"],
    }, headers=headers)
    assert duplikat.status_code == 409, duplikat.text

    slug_buruk = client.post("/api/targets", json={
        "id": "Tidak_Valid!", "program_name": "x", "platform": "vdp",
        "asset_type": "web", "primary_host": "h.example", "in_scope_hosts": [],
    }, headers=headers)
    assert slug_buruk.status_code == 422, slug_buruk.text


def test_worker_dapat_ingest_event(client):
    token, headers = _token(client, "w1", "worker")
    r = client.post("/api/telemetry/event", json={
        "agent_id": "worker1", "event_type": "worker.heartbeat", "payload": {"slot": 1},
    }, headers=headers)
    assert r.status_code == 201, r.text
    assert "id" in r.json()

    r2 = client.post("/api/telemetry/event", json={
        "agent_id": "worker1", "event_type": "event.tidak_terdaftar", "payload": {},
    }, headers=headers)
    assert r2.status_code == 422, r2.text


def test_events_since_id_cursor(client):
    token, headers = _token(client, "ev1", "worker")
    ids = []
    for i in range(3):
        r = client.post("/api/telemetry/event", json={
            "agent_id": "worker1", "event_type": "worker.heartbeat", "payload": {"i": i},
        }, headers=headers)
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
    r = client.get(f"/api/events?since_id={ids[0]}&limit=10", headers=headers)
    assert r.status_code == 200
    data = r.json()
    assert data["last_id"] == ids[-1]
    assert [e["id"] for e in data["items"]] == ids[1:]


def test_quarantine_tanpa_reason_400(client):
    _, op_h = _token(client, "opq", "operator")
    client.post("/api/targets", json={
        "id": "qq", "program_name": "P", "platform": "vdp", "asset_type": "web",
        "primary_host": "h.example", "in_scope_hosts": [],
    }, headers=op_h)
    r = client.post("/api/targets/qq/quarantine", json={}, headers=op_h)
    assert r.status_code == 400, r.text


def test_switch_kill_wajib_confirm(client):
    _, op_h = _token(client, "ops", "operator")
    r = client.post("/api/control/switch", json={"key": "kill_switch_active", "value": 1, "confirm": False},
                    headers=op_h)
    assert r.status_code == 400, r.text
    r = client.post("/api/control/switch", json={"key": "kill_switch_active", "value": 1, "confirm": True},
                    headers=op_h)
    assert r.status_code == 200, r.text
    r = client.post("/api/control/switch", json={"key": "scheduler_status", "value": "invalid", "confirm": False},
                    headers=op_h)
    assert r.status_code == 422, r.text


def test_healthz_publik(client):
    r = client.get("/healthz")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["db"] == "ok"
    assert "orchestrator" in body
    assert "version" in body
