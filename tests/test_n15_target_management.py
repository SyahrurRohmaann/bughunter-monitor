"""N15: manajemen target lanjutan — priority, delete guarded, model di discovery.

Semua tes memakai DB SQLite fresh + httpx.MockTransport; tidak ada jaringan nyata.
"""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

import controlplane.db.conn as conn_mod
import controlplane.orchestrator.discovery as disc
from controlplane.api import auth
from controlplane.db import migrate as migrate_mod
from controlplane.db.conn import get_conn
from controlplane.db.seed import seed_switches


@pytest.fixture()
def fresh(tmp_path, monkeypatch):
    path = tmp_path / "control_n15.db"
    monkeypatch.setattr(conn_mod, "DB_PATH", str(path))
    conn_mod._local.con = None
    migrate_mod.migrate()
    seed_switches()
    return path


@pytest.fixture()
def client(fresh):
    from controlplane.api.main import create_app
    return TestClient(create_app())


_seq = 0


def _token(role):
    global _seq
    _seq += 1
    raw, _ = auth.create_token(f"n15-{role}-{_seq}", role)
    return {"Authorization": f"Bearer {raw}"}


def _operator():
    return _token("operator")


def _seed_target(con, tid="t-one", status="queued"):
    con.execute(
        "INSERT INTO targets (id, program_name, platform, asset_type, primary_host,"
        " in_scope_hosts, status) VALUES (?, 'Demo', 'bugcrowd', 'web', 'one.example',"
        " '[\"one.example\"]', ?)", (tid, status))
    con.commit()


def _live_mock(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "bountyindex" in url:
            return httpx.Response(200, json=[])
        if "bounty-targets-data" in url:
            return httpx.Response(200, json=[])
        return httpx.Response(200, text="{}")
    disc.set_http_factory(lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(disc, "set_http_factory", disc.set_http_factory)


# --- migrasi 007 ---------------------------------------------------------------

def test_migrasi_007_kolom_priority_dan_model(fresh):
    con = get_conn()
    cols = {r["name"] for r in con.execute("PRAGMA table_info(targets)")}
    rcols = {r["name"] for r in con.execute("PRAGMA table_info(discovery_runs)")}
    assert "priority" in cols
    assert {"provider_id", "model_id", "platform"} <= rcols
    assert 7 in migrate_mod.applied_versions()


def test_priority_default_100_dan_serialize(fresh, client):
    con = get_conn()
    _seed_target(con)
    r = client.get("/api/targets", headers=_operator())
    assert r.status_code == 200
    assert r.json()["items"][0]["priority"] == 100


# --- PATCH priority ------------------------------------------------------------

def test_patch_priority_mengubah_urutan_list(fresh, client):
    con = get_conn()
    _seed_target(con, "t-a")
    _seed_target(con, "t-b")
    r = client.patch("/api/targets/t-b", headers=_operator(), json={"priority": 1})
    assert r.status_code == 200, r.text
    assert r.json()["priority"] == 1
    ids = [t["id"] for t in client.get("/api/targets", headers=_operator()).json()["items"]]
    assert ids == ["t-b", "t-a"]


def test_patch_priority_viewer_ditolak(fresh, client):
    con = get_conn()
    _seed_target(con)
    r = client.patch("/api/targets/t-one", headers=_token("viewer"), json={"priority": 1})
    assert r.status_code == 403


# --- DELETE guarded ------------------------------------------------------------

def test_delete_target_queued_berhasil(fresh, client):
    con = get_conn()
    _seed_target(con)
    r = client.delete("/api/targets/t-one", headers=_operator())
    assert r.status_code == 204, r.text
    assert con.execute("SELECT COUNT(*) FROM targets WHERE id='t-one'").fetchone()[0] == 0


def test_delete_target_active_ditolak_409(fresh, client):
    con = get_conn()
    _seed_target(con, status="active")
    r = client.delete("/api/targets/t-one", headers=_operator())
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "target_active"


def test_delete_target_running_run_ditolak_409(fresh, client):
    con = get_conn()
    _seed_target(con)
    con.execute(
        "INSERT INTO worker_runs (id, target_id, role, status) VALUES"
        " ('r-run', 't-one', 'worker', 'running')")
    con.commit()
    r = client.delete("/api/targets/t-one", headers=_operator())
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "target_has_running_run"


def test_delete_tidak_hapus_event_append_only(fresh, client):
    con = get_conn()
    _seed_target(con)
    from controlplane.db.queries import insert_event
    insert_event(con, agent_id="op", event_type="task.started",
                 payload={"x": 1}, target_id="t-one")
    con.commit()
    r = client.delete("/api/targets/t-one", headers=_operator())
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "target_has_events"
    rows = con.execute("SELECT target_id, event_type FROM pipeline_events").fetchall()
    assert any(row["event_type"] == "task.started" and row["target_id"] == "t-one"
               for row in rows)


def test_delete_viewer_ditolak(fresh, client):
    con = get_conn()
    _seed_target(con)
    assert client.delete("/api/targets/t-one", headers=_token("viewer")).status_code == 403


# --- model validation di discover ---------------------------------------------

def test_discover_model_terdaftar_diterima(fresh, client, monkeypatch):
    con = get_conn()
    now = "2026-11-29T00:00:00Z"
    con.execute(
        "INSERT INTO model_providers (id, name, base_url, api_key_ref, api_mode, enabled)"
        " VALUES ('p1', 'P', 'http://x/v1', '/tmp/x', 'chat_completions', 1)")
    con.execute(
        "INSERT INTO model_catalog (provider_id, model_id, context_length, fetched_at)"
        " VALUES ('p1', 'm1', 1000, ?)", (now,))
    con.commit()
    disc.set_http_factory(lambda: httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=[]))))
    try:
        r = client.post("/api/targets/discover", headers=_operator(),
                        json={"provider_id": "p1", "model_id": "m1", "platform": "bugcrowd"})
    finally:
        disc.set_http_factory(None)
    assert r.status_code == 200, r.text
    row = con.execute("SELECT * FROM discovery_runs ORDER BY started_at DESC LIMIT 1").fetchone()
    assert row["provider_id"] == "p1"
    assert row["model_id"] == "m1"
    assert row["platform"] == "bugcrowd"


def test_discover_model_tak_terdaftar_422(fresh, client):
    r = client.post("/api/targets/discover", headers=_operator(),
                    json={"provider_id": "p1", "model_id": "ghost"})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "model_not_registered"


def test_discover_platform_tak_didukung_422(fresh, client):
    r = client.post("/api/targets/discover", headers=_operator(),
                    json={"platform": "unknown"})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "platform_not_supported"

# --- N22: tambah target manual + import memakai platform kandidat ------------

def test_post_target_manual_berhasil(fresh, client):
    r = client.post("/api/targets", headers=_operator(), json={
        "id": "acme-web", "program_name": "Acme", "platform": "bugcrowd",
        "asset_type": "web", "primary_host": "app.acme.com",
        "in_scope_hosts": ["app.acme.com", "*.acme.com"],
    })
    assert r.status_code == 201, r.text
    assert r.json()["id"] == "acme-web"
    assert r.json()["status"] == "queued"
    ids = [t["id"] for t in client.get("/api/targets", headers=_operator()).json()["items"]]
    assert "acme-web" in ids


def test_post_target_id_invalid_422(fresh, client):
    r = client.post("/api/targets", headers=_operator(), json={
        "id": "A", "program_name": "Bad", "platform": "bugcrowd",
        "asset_type": "web", "primary_host": "a.com", "in_scope_hosts": ["a.com"],
    })
    assert r.status_code == 422, r.text


def test_post_target_duplikat_409(fresh, client):
    _seed_target(get_conn(), tid="dupe")
    r = client.post("/api/targets", headers=_operator(), json={
        "id": "dupe", "program_name": "D", "platform": "bugcrowd",
        "asset_type": "web", "primary_host": "d.com", "in_scope_hosts": ["d.com"],
    })
    assert r.status_code == 409, r.text


def test_import_candidate_memakai_platform_kandidat(fresh):
    con = get_conn()
    # Intel dianggap fresh (policy terisi + expiry jauh) agar import tidak
    # memicu fetch_intel (yang memerlukan jaringan).
    con.execute(
        "INSERT INTO candidate_targets (id, platform, name, primary_host,"
        " in_scope_hosts, state, source, intel_policy_md, intel_expires_at) VALUES"
        " ('hc-1', 'hackerone', 'HC', 'hc.example', '[\"hc.example\"]', 'ready',"
        " 'manual', 'policy', '2099-01-01T00:00:00+00:00')")
    con.commit()
    disc.import_candidate(con, "hc-1", actor="op")
    row = con.execute("SELECT platform FROM targets WHERE id='hc-1'").fetchone()
    assert row["platform"] == "hackerone"
