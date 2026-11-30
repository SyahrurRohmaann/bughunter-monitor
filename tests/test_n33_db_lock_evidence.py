"""N33: кейakapan DB (zombie run) + integritas bukti worker.

Dua penyakit yang sama bentuknya: run yang diam setelah kegagalan (row
``worker_runs`` `running` tetap, slot MAX_WORKERS tersandung) dan output yang
diharapkan tapi tak terverifikasi. Tes di bawah jalankan kode PRODUK lewat
seam yang sama dengan test lain (sqlite tmp, httpx.MockTransport, TestClient).

Created for N33 closure: lock-retry + crash-close + real-tool evidence path.
"""

import json
import sqlite3

import httpx
import pytest
from fastapi.testclient import TestClient

import controlplane.agent.loop as loop_mod
import controlplane.db.conn as conn_mod
from controlplane.agent.client import AgentClient
from controlplane.agent.loop import (
    EXIT_OK,
    EXIT_SCOPE,
    EXIT_STEPS,
    AgentLoop,
)
from controlplane.db import migrate as migrate_mod
from controlplane.db.seed import seed_switches

BASE = "http://fake.local/v1"


class FlakyCon:
    """Wrapper yang memfail baris SQLite terkunci N kali lalu menyerah."""

    def __init__(self, con, failures):
        self._con = con
        self.failures = failures

    def execute(self, *args, **kwargs):
        if self.failures > 0:
            self.failures -= 1
            raise sqlite3.OperationalError("database is locked")
        return self._con.execute(*args, **kwargs)

    def rollback(self):
        return self._con.rollback()

    def commit(self):
        return self._con.commit()


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(conn_mod, "DB_PATH", str(tmp_path / "n33.db"))
    conn_mod._local.con = None
    migrate_mod.migrate()
    seed_switches()
    con = conn_mod.get_conn()
    con.execute(
        "INSERT INTO targets (id, program_name, platform, asset_type, primary_host,"
        " in_scope_hosts, status) VALUES"
        " ('t1','N33','independent','web','app.example.com','[\"*.example.com\"]','queued')")
    con.commit()
    return con


def _client(responses):
    seq = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=seq.pop(0) if len(seq) > 1 else seq[0])

    return AgentClient(base_url=BASE, model_id="test", api_key="sk-uji",
                       transport=httpx.MockTransport(handler))


def _assistant(tool_calls=None, content=None, finish="tool_calls"):
    msg = {"role": "assistant", "content": content}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return {"choices": [{"message": msg, "finish_reason": finish}]}


def _tool_call(name, args, call_id="c1"):
    return {"id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)}}


def _seed_run(con, run_id="r1"):
    con.execute("INSERT INTO worker_runs (id, target_id, role, status)"
                 " VALUES (?,?,?,'running')", (run_id, "t1", "worker"))
    con.commit()


def _loop(db, client, run_id="r1", **kw):
    return AgentLoop(run_id=run_id, target_id="t1", client=client, con=db,
                     in_scope_hosts=["*.example.com"], **kw)


# --- N33a: lock SQLite di-retry, gagal tetap tercatat ---------------------------

def test_write_retry_menyusul_setelah_lock(db):
    """_write_retry berhenti bila tersalah (bukan menangguhkan run)."""
    _seed_run(db)
    flaky = FlakyCon(db, failures=1)
    loop = _loop(flaky, _client([]))
    cur = loop._write_retry(
        "INSERT INTO agent_messages (run_id, seq, role, content, tool_calls, tool_call_id)"
        " VALUES (?,?,?,?,?,?)",
        ("r1", 0, "user", "retry", None, None))
    assert cur is not None
    n = db.execute("SELECT COUNT(*) FROM agent_messages WHERE run_id='r1'").fetchone()[0]
    assert n == 1


def test_write_retry_gagal_ke_4_kali_disebut(db, capsys):
    """Kegagalan permanen -> None + pesan stderr, TIDAK exception keluar."""
    _seed_run(db)
    flaky = FlakyCon(db, failures=99)
    loop = _loop(flaky, _client([]))
    cur = loop._write_retry(
        "INSERT INTO agent_messages (run_id, seq, role, content, tool_calls, tool_call_id)"
        " VALUES (?,?,?,?,?,?)",
        ("r1", 0, "user", "x", None, None))
    assert cur is None
    assert "write gagal" in capsys.readouterr().err


def test_event_kegagalan_tidak_mematikan_run(db, capsys):
    """_event retry; event gagal -> stderr + tetap lanjut (audit tak menutup run)."""
    _seed_run(db)
    flaky = FlakyCon(db, failures=99)
    loop = _loop(flaky, _client([]))
    loop._event("agent.step", {"note": "x"})  # jangan raise
    assert "event agent.step gagal" in capsys.readouterr().err


def test_heartbeat_kegagalan_tetap_lewat(db, capsys):
    _seed_run(db)
    flaky = FlakyCon(db, failures=99)
    loop = _loop(flaky, _client([]))
    loop.heartbeat()  # jangan raise


def test_main_tutup_run_saat_loop_crash(db, monkeypatch):
    """Bungkus run_agent: exception tak tertangkap -> row failed, bukan running."""
    _seed_run(db)
    monkeypatch.setattr(loop_mod, "run_agent", lambda **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    code = loop_mod.main(["--run-id", "r1"])
    assert code == EXIT_STEPS
    row = db.execute("SELECT status, exit_code FROM worker_runs WHERE id='r1'").fetchone()
    assert row["status"] == "failed"
    assert row["exit_code"] == EXIT_STEPS


# --- N33b: worker pakai tool beneran, bukti benar-benar masuk draft ------------

def test_worker_real_http_request_feeds_transcript_and_finding(db):
    """Model -> http_request nyata (MockTransport) -> report_finding -> draft."""
    _seed_run(db)
    seq = []
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "fake.local":
            payload = seq.pop(0) if len(seq) > 1 else seq[0]
            return httpx.Response(200, json=payload)
        calls.append(str(request.url))
        return httpx.Response(200, json={"status": "ok", "internal": "marker-42"})

    seq.extend([
        _assistant([_tool_call("http_request",
                               {"method": "GET", "url": "https://app.example.com/status"})]),
        _assistant([_tool_call("report_finding", {
            "title": "[Info] in /status exposes internal marker",
            "bug_class": "sensitive_data_exposure", "severity": "low",
            "poc_markdown": (
                "## Title\n`[Info] in /status exposes internal marker`\n"
                "## Vulnerable Component & Prerequisites\n- GET /status\n"
                "## Steps to Reproduce\nGET https://app.example.com/status HTTP/1.1\n"
                "## Impact\nEVIDENCE: status 200 body marker-42\n"
                "## VRT\n`sensitive_data_exposure`\n"),
            "raw_request_response": "GET /status HTTP/1.1\nHost: app.example.com\n\n200 OK\n"
                                      "{\"internal\":\":\"deterministic\"}"})]),
        _assistant([_tool_call("finish", {"summary": "ok"})]),
    ])
    client = AgentClient(base_url=BASE, model_id="m", api_key="k",
                         transport=httpx.MockTransport(handler))
    loop = _loop(db, client)
    loop.ctx.transport = httpx.MockTransport(handler)
    assert loop.run() == EXIT_OK
    assert calls and calls[0].endswith("https://app.example.com/status")


    ti = [dict(r) for r in db.execute(
        "SELECT tool_name, in_scope, exit_code FROM tool_invocations WHERE run_id='r1'"
        " ORDER BY seq").fetchall()]
    assert any(t["tool_name"] == "http_request" and t["in_scope"] == 1 and t["exit_code"] == 0
               for t in ti)
    # konten tool nyata masuk transkrip (bukan dugaan model)
    tool_msgs = [dict(r) for r in db.execute(
        "SELECT content FROM agent_messages WHERE run_id='r1' AND role='tool'"
        " ORDER BY seq").fetchall()]
    assert any("marker-42" in m["content"] for m in tool_msgs)

    f = db.execute("SELECT status, poc_markdown, raw_request_response FROM findings"
                   " WHERE target_id='t1'").fetchone()
    assert f["status"] == "draft"  # draft, belum valid
    assert "marker-42" in (f["poc_markdown"] or "")
    assert f["raw_request_response"]


def test_scope_violation_tidak_dieksekusi_dan_ejac_20(db):
    """Hard rule #5: host di luar scope -> executor NOL panggilan, exit 20."""
    _seed_run(db)
    spy_calls = []

    def spy(args, ctx):
        spy_calls.append(args)
        return "seharusnya tidak jalan"

    client = _client([
        _assistant([_tool_call("http_request",
                               {"method": "GET", "url": "https://evil.com/x"})]),
        _assistant([_tool_call("finish", {"summary": "tidak sampai"})])
    ])
    loop = _loop(db, client)
    loop.ctx.executors = {**loop.ctx.executors, "http_request": spy}
    assert loop.run() == EXIT_SCOPE
    assert spy_calls == []
    # status run ditutup lewat main()/_close_run, bukan loop.run() -- lihat
    # test_main_writes_scope_violation_exit di test_agent_entrypoint.py.


# --- N33c: API tambah target (bukan insert DB langsung) -------------------------

def test_post_target_via_api(tmp_path, monkeypatch):
    monkeypatch.setattr(conn_mod, "DB_PATH", str(tmp_path / "api.db"))
    conn_mod._local.con = None
    migrate_mod.migrate()
    seed_switches()
    from controlplane.api import auth as api_auth
    from controlplane.api.main import create_app

    c = TestClient(create_app())
    tok, _ = api_auth.create_token("e2e-operator", "operator")
    h = {"Authorization": f"Bearer {tok}"}
    r = c.post("/api/targets", headers=h, json={
        "id": "e2e-api-target",
        "program_name": "E2E",
        "platform": "independent",
        "asset_type": "web",
        "primary_host": "app.example.com",
        "in_scope_hosts": ["*.example.com"],
    })
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "queued"
    listed = c.get("/api/targets", headers=h).json()
    assert any(t["id"] == "e2e-api-target" for t in listed["items"])
    # duplikat -> 409
    r2 = c.post("/api/targets", headers=h, json={
        "id": "e2e-api-target", "program_name": "E2E", "platform": "independent",
        "asset_type": "web", "primary_host": "app.example.com",
        "in_scope_hosts": ["*.example.com"]})
    assert r2.status_code == 409, r2.text
