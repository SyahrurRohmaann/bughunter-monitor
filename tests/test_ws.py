"""Tes WebSocket ``/ws`` (TN4.1–TN4.5, 04-api-spec.md §6/§7).

Memakai ``TestClient.websocket_connect()`` Starlette — tidak perlu server
sungguhan. Waktu tunggu dijaga kecil: ``AUTH_TIMEOUT_S`` dan ``TAIL_INTERVAL_S``
di-monkeypatch per tes, dan tidak ada ``sleep`` panjang.

Kontrak yang dibuktikan:
1. tanpa auth -> tutup 4401;
2. ``?token=`` -> frame ``hello {last_event_id}``;
3. auth lewat pesan pertama ``{"type":"auth","token"}``;
4. event baru (disisipkan setelah connect) tiba < 2 dtk;
5. ``resume``/``since_id`` mengirim backlog berurutan tanpa celah;
6. backlog dibatasi ``BACKLOG_MAX`` (500);
7. run ``running`` -> frame ``state {entity:"run"}``;
8. ``Outbox`` menolak put melebihi ``maxsize`` dengan ``_Backpressure``.
"""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import controlplane.db.conn as conn_mod
from controlplane.api import auth
from controlplane.api import ws as ws_mod
from controlplane.api.ws import CLOSE_UNAUTHORIZED, Outbox, _Backpressure
from controlplane.db import migrate as migrate_mod
from controlplane.db.queries import insert_event
from controlplane.db.seed import seed_switches


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(conn_mod, "DB_PATH", str(tmp_path / "ws.db"))
    conn_mod._local.con = None
    migrate_mod.migrate()
    seed_switches()
    con = conn_mod.get_conn()
    con.execute(
        "INSERT INTO targets (id, program_name, platform, asset_type, primary_host, in_scope_hosts)"
        " VALUES ('t1','Uji','independent','web','app.example.com','[\"*.example.com\"]')")
    con.commit()
    token, row = auth.create_token("ws-viewer", "viewer")
    from controlplane.api.main import create_app
    return {"client": TestClient(create_app()), "con": con, "token": token, "token_row": row}


def _add_events(con, n: int, start: int = 0) -> list[int]:
    ids = []
    for i in range(n):
        ids.append(insert_event(con, agent_id="worker-uji", event_type="worker.heartbeat",
                                payload={"i": start + i}))
    con.commit()
    return ids


def _recv_json(ws) -> dict:
    return json.loads(ws.receive_text())


def _recv_until(ws, predicate, max_frames: int = 30) -> dict:
    """Baca frame sampai ``predicate(frame)`` benar. Batas frame mencegah hang."""
    for _ in range(max_frames):
        frame = _recv_json(ws)
        if predicate(frame):
            return frame
    raise AssertionError(f"frame yang ditunggu tidak muncul dalam {max_frames} frame")


# --- 1. tanpa auth ------------------------------------------------------------

def test_tanpa_auth_tutup_4401(env, monkeypatch):
    monkeypatch.setattr(ws_mod, "AUTH_TIMEOUT_S", 0.2)
    with env["client"].websocket_connect("/ws") as ws:
        with pytest.raises(WebSocketDisconnect) as excinfo:
            ws.receive_text()
    assert excinfo.value.code == CLOSE_UNAUTHORIZED == 4401


# --- 2. hello lewat query token ----------------------------------------------

def test_hello_lewat_query_token(env):
    ids = _add_events(env["con"], 3)
    with env["client"].websocket_connect(f"/ws?token={env['token']}") as ws:
        hello = _recv_json(ws)
    assert hello == {"type": "hello", "last_event_id": ids[-1]}


# --- 3. auth lewat pesan pertama ---------------------------------------------

def test_auth_lewat_pesan_pertama(env, monkeypatch):
    monkeypatch.setattr(ws_mod, "AUTH_TIMEOUT_S", 2.0)
    ids = _add_events(env["con"], 2)
    with env["client"].websocket_connect("/ws") as ws:
        ws.send_json({"type": "auth", "token": env["token"]})
        hello = _recv_json(ws)
    assert hello["type"] == "hello"
    assert hello["last_event_id"] == ids[-1]


# --- 4. event baru tiba cepat ------------------------------------------------

def test_event_baru_tiba_kurang_dari_dua_detik(env, monkeypatch):
    monkeypatch.setattr(ws_mod, "TAIL_INTERVAL_S", 0.05)
    with env["client"].websocket_connect(f"/ws?token={env['token']}") as ws:
        assert _recv_json(ws)["type"] == "hello"
        started = time.monotonic()
        event_id = _add_events(env["con"], 1)[0]
        frame = _recv_until(ws, lambda f: f.get("type") == "event")
        elapsed = time.monotonic() - started
    assert frame["data"]["id"] == event_id
    assert elapsed < 2.0, f"event tiba setelah {elapsed:.2f} dtk"


# --- 5. resume since_id tanpa celah ------------------------------------------

def test_resume_since_id_berurutan_tanpa_celah(env, monkeypatch):
    monkeypatch.setattr(ws_mod, "TAIL_INTERVAL_S", 0.5)
    ids = _add_events(env["con"], 20)
    since = ids[4]
    expected = ids[5:]
    with env["client"].websocket_connect(f"/ws?token={env['token']}&since_id={since}") as ws:
        assert _recv_json(ws) == {"type": "hello", "last_event_id": since}
        received = [_recv_json(ws)["data"]["id"] for _ in expected]
    assert received == expected, "backlog harus berurutan tanpa celah"


# --- 6. backlog dibatasi BACKLOG_MAX ----------------------------------------

def test_backlog_dibatasi_max(env, monkeypatch):
    # Tail dimatikan supaya yang dihitung hanya burst backlog awal.
    monkeypatch.setattr(ws_mod, "TAIL_INTERVAL_S", 30.0)
    _add_events(env["con"], 600)
    assert ws_mod.BACKLOG_MAX == 500
    with env["client"].websocket_connect(f"/ws?token={env['token']}&since_id=0") as ws:
        assert _recv_json(ws) == {"type": "hello", "last_event_id": 0}
        first_burst = []
        for _ in range(ws_mod.BACKLOG_MAX):
            frame = _recv_json(ws)
            assert frame["type"] == "event"
            first_burst.append(frame["data"]["id"])
    assert len(first_burst) == 500, "backlog harus berhenti di BACKLOG_MAX"
    assert first_burst == list(range(1, 501)), "backlog harus id 1..500, bukan semua 600"


# --- 7. state frame run ------------------------------------------------------

def test_state_frame_run(env, monkeypatch):
    monkeypatch.setattr(ws_mod, "TAIL_INTERVAL_S", 0.05)
    con = env["con"]
    con.execute(
        "INSERT INTO worker_runs (id, target_id, role, status, last_heartbeat_at)"
        " VALUES ('run-ws','t1','worker','running', CURRENT_TIMESTAMP)")
    con.execute(
        "INSERT INTO agent_messages (run_id, seq, role, content)"
        " VALUES ('run-ws', 0, 'user', 'halo')")
    con.execute(
        "INSERT INTO tool_invocations (run_id, seq, tool_name, args, target_host, in_scope,"
        " exit_code) VALUES ('run-ws', 0, 'run_tool', '{}', 'app.example.com', 1, 0)")
    con.commit()

    with env["client"].websocket_connect(f"/ws?token={env['token']}") as ws:
        assert _recv_json(ws)["type"] == "hello"
        frame = _recv_until(ws, lambda f: f.get("type") == "state")
    assert frame["entity"] == "run"
    data = frame["data"]
    assert data["run_id"] == "run-ws"
    assert data["status"] == "running"
    assert data["step"] == 1
    assert data["last_tool"] == "run_tool"


# --- 8. Outbox backpressure --------------------------------------------------

def test_outbox_menolak_put_melebihi_maxsize():
    async def scenario():
        box = Outbox(maxsize=1)
        await box.put("pertama")
        with pytest.raises(_Backpressure):
            await box.put("kedua")
        assert box.qsize == 1
        assert await box.get() == "pertama"

    asyncio.run(scenario())
