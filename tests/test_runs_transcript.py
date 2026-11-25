"""Tes transkrip run: GET /api/runs/{id}/messages + /tools (04-api-spec.md §34–§35).

Yang dibuktikan:
- urutan ``seq`` naik dan ``next_seq`` benar (termasuk saat kosong);
- ``after_seq`` benar-benar memfilter (tidak ada item <= after_seq);
- ``limit`` dipotong ke 200 walau klien meminta 5000;
- ``tool_calls`` TEXT JSON di-parse jadi array; ``NULL`` tetap ``null``;
- ``in_scope`` INTEGER 0/1 -> boolean; ``NULL`` tetap ``null``;
- ``offset`` dan ``total`` pada /tools;
- run tidak ada -> 404, tanpa token -> 401.

Fixture mengikuti pola tests/test_m2_auth_api.py (DB fresh di tmp_path).
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

import controlplane.db.conn as conn_mod
from controlplane.api import auth
from controlplane.db import migrate as migrate_mod
from controlplane.db.seed import seed_switches

RUN_ID = "run-transkrip-1"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(conn_mod, "DB_PATH", str(tmp_path / "transcript.db"))
    conn_mod._local.con = None
    migrate_mod.migrate()
    seed_switches()
    from controlplane.api.main import create_app
    client = TestClient(create_app())
    con = conn_mod.get_conn()
    con.execute(
        "INSERT INTO targets (id, program_name, platform, asset_type, primary_host, in_scope_hosts)"
        " VALUES ('t1','Uji','independent','web','app.example.com','[\"*.example.com\"]')")
    con.execute(
        "INSERT INTO worker_runs (id, target_id, role, status) VALUES (?, 't1', 'worker', 'running')",
        (RUN_ID,))
    con.commit()
    token, _row = auth.create_token("viewer-transkrip", "viewer")
    return {"client": client, "con": con, "headers": {"Authorization": f"Bearer {token}"}}


def _add_message(con, seq: int, role: str = "assistant", content: str | None = "isi",
                 tool_calls: list | None = None, tool_call_id: str | None = None) -> None:
    con.execute(
        "INSERT INTO agent_messages (run_id, seq, role, content, tool_calls, tool_call_id)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (RUN_ID, seq, role, content,
         json.dumps(tool_calls) if tool_calls is not None else None, tool_call_id))
    con.commit()


def _add_tool(con, seq: int, tool_name: str, args: dict, target_host: str | None = None,
              in_scope: int | None = None, exit_code: int | None = None,
              duration_ms: int | None = None) -> None:
    con.execute(
        "INSERT INTO tool_invocations (run_id, seq, tool_name, args, target_host, in_scope,"
        " exit_code, output_excerpt, duration_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (RUN_ID, seq, tool_name, json.dumps(args), target_host, in_scope, exit_code,
         "keluaran-dipotong", duration_ms))
    con.commit()


# --- /messages ---------------------------------------------------------------

def test_messages_urut_dan_next_seq(env):
    for seq in (0, 1, 2):
        _add_message(env["con"], seq, content=f"pesan-{seq}")

    r = env["client"].get(f"/api/runs/{RUN_ID}/messages", headers=env["headers"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert [m["seq"] for m in body["items"]] == [0, 1, 2]
    assert [m["content"] for m in body["items"]] == ["pesan-0", "pesan-1", "pesan-2"]
    assert body["next_seq"] == 3


def test_messages_kosong_next_seq_after_seq_plus_satu(env):
    r = env["client"].get(f"/api/runs/{RUN_ID}/messages?after_seq=7", headers=env["headers"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["items"] == []
    assert body["next_seq"] == 8


def test_messages_after_seq_memfilter(env):
    for seq in range(5):
        _add_message(env["con"], seq, content=f"pesan-{seq}")

    r = env["client"].get(f"/api/runs/{RUN_ID}/messages?after_seq=2", headers=env["headers"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert [m["seq"] for m in body["items"]] == [3, 4]
    assert all(m["seq"] > 2 for m in body["items"])
    assert body["next_seq"] == 5


def test_messages_limit_dipotong_ke_200(env):
    for seq in range(250):
        _add_message(env["con"], seq, content=f"pesan-{seq}")

    r = env["client"].get(f"/api/runs/{RUN_ID}/messages?limit=5000", headers=env["headers"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["items"]) == 200
    assert body["items"][-1]["seq"] == 199
    assert body["next_seq"] == 200


def test_messages_tool_calls_json_diparse_dan_null_tetap_null(env):
    calls = [{"id": "call_1", "type": "function",
              "function": {"name": "run_tool", "arguments": "{}"}}]
    _add_message(env["con"], 0, content=None, tool_calls=calls)
    _add_message(env["con"], 1, role="tool", content="hasil", tool_call_id="call_1")

    body = env["client"].get(f"/api/runs/{RUN_ID}/messages", headers=env["headers"]).json()
    assert body["items"][0]["tool_calls"] == calls
    assert isinstance(body["items"][0]["tool_calls"], list)
    assert body["items"][1]["tool_calls"] is None
    assert body["items"][1]["tool_call_id"] == "call_1"


def test_messages_run_tidak_ada_404(env):
    r = env["client"].get("/api/runs/tidak-ada/messages", headers=env["headers"])
    assert r.status_code == 404, r.text
    assert r.json()["error"]["code"] == "not_found"


def test_messages_tanpa_token_401(env):
    r = env["client"].get(f"/api/runs/{RUN_ID}/messages")
    assert r.status_code == 401, r.text
    assert r.json()["error"]["code"] == "unauthorized"


# --- /tools ------------------------------------------------------------------

def test_tools_args_diparse_in_scope_boolean_total(env):
    _add_tool(env["con"], 0, "run_tool", {"tool": "httpx", "target_host": "app.example.com"},
              target_host="app.example.com", in_scope=1, exit_code=0, duration_ms=1842)
    _add_tool(env["con"], 1, "run_tool", {"tool": "nuclei", "target_host": "evil.example.org"},
              target_host="evil.example.org", in_scope=0, exit_code=None)
    _add_tool(env["con"], 2, "finish", {"reason": "selesai"}, in_scope=None)

    r = env["client"].get(f"/api/runs/{RUN_ID}/tools", headers=env["headers"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 3
    assert [i["seq"] for i in body["items"]] == [0, 1, 2]

    first, second, third = body["items"]
    assert first["args"] == {"tool": "httpx", "target_host": "app.example.com"}
    assert first["in_scope"] is True
    assert second["in_scope"] is False
    assert third["in_scope"] is None
    assert third["target_host"] is None
    assert first["duration_ms"] == 1842


def test_tools_offset_bekerja(env):
    for seq in range(4):
        _add_tool(env["con"], seq, "finish", {"i": seq}, in_scope=None)

    r = env["client"].get(f"/api/runs/{RUN_ID}/tools?limit=2&offset=2", headers=env["headers"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 4
    assert [i["seq"] for i in body["items"]] == [2, 3]
    assert [i["args"] for i in body["items"]] == [{"i": 2}, {"i": 3}]


def test_tools_limit_dipotong_ke_200(env):
    for seq in range(230):
        _add_tool(env["con"], seq, "finish", {"i": seq}, in_scope=None)

    body = env["client"].get(
        f"/api/runs/{RUN_ID}/tools?limit=5000", headers=env["headers"]).json()
    assert len(body["items"]) == 200
    assert body["total"] == 230


def test_tools_run_tidak_ada_404(env):
    r = env["client"].get("/api/runs/tidak-ada/tools", headers=env["headers"])
    assert r.status_code == 404, r.text
    assert r.json()["error"]["code"] == "not_found"


def test_tools_tanpa_token_401(env):
    r = env["client"].get(f"/api/runs/{RUN_ID}/tools")
    assert r.status_code == 401, r.text
