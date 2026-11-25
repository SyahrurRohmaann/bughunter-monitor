"""Tes regresi N7: empat temuan GAGAL dari `docs/security-audit.md`.

| Bug | Temuan | Tes |
| --- | --- | --- |
| BUG 1 | `GET /api/usage` 500 (alias SQL `AS to`) | `test_usage_200_dan_mengembalikan_angka` |
| BUG 2 | payload telemetry tidak diredaksi sebelum insert | `test_telemetry_event_meredaksi_payload_sebelum_simpan` |
| BUG 3 | pola `sk-` gagal pada key bertanda hubung | `test_redaksi_sk_ant_proj_dan_header_non_standar` |
| BUG 4 | kill switch tidak `killpg` run berjalan | `test_kill_switch_membunuh_run_running` |

Aturan: `os.killpg` TIDAK pernah dipanggil sungguhan di sini — selalu
di-monkeypatch. Tidak ada nilai rahasia yang dicetak ke log/pesan tes.
"""

from __future__ import annotations

import json
import os

import pytest
from fastapi.testclient import TestClient

import controlplane.db.conn as conn_mod
from controlplane.api import auth
from controlplane.api.redact import redact_payload, redact_text
from controlplane.db import migrate as migrate_mod
from controlplane.db.seed import seed_switches


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db_path = tmp_path / "control_n7.db"
    monkeypatch.setattr(conn_mod, "DB_PATH", str(db_path))
    monkeypatch.setenv("CP_SECRETS_DIR", str(tmp_path / "secrets"))
    conn_mod._local.con = None
    migrate_mod.migrate()
    seed_switches()
    con = conn_mod.get_conn()
    con.execute(
        "INSERT INTO targets (id, program_name, platform, asset_type, primary_host, in_scope_hosts)"
        " VALUES ('t1','Uji N7','independent','web','app.example.com','[\"*.example.com\"]')")
    con.commit()
    from controlplane.api.main import create_app
    return {"client": TestClient(create_app()), "con": con, "db_path": db_path}


@pytest.fixture()
def op(env):
    token, _row = auth.create_token("n7-operator", "operator")
    return {"Authorization": f"Bearer {token}"}


# --- BUG 1: /api/usage tidak lagi 500 ----------------------------------------

def test_usage_200_dan_mengembalikan_angka(env, op):
    """Dulu: `sqlite3.OperationalError: near "to": syntax error` -> 500."""
    r = env["client"].get("/api/usage", headers=op)
    assert r.status_code == 200, r.text
    assert r.json() == {"window": "1d", "tokens_in": 0, "tokens_out": 0,
                        "requests": 0, "limit": None}

    con = env["con"]
    con.execute(
        "INSERT INTO usage_counters (window_start, provider, tokens_in, tokens_out, requests)"
        " VALUES (datetime('now'), 'uji', 11, 7, 3)")
    con.commit()
    body = env["client"].get("/api/usage", headers=op).json()
    assert body["tokens_in"] == 11
    assert body["tokens_out"] == 7
    assert body["requests"] == 3


# --- BUG 2: ingest telemetry meredaksi payload --------------------------------

def test_telemetry_event_meredaksi_payload_sebelum_simpan(env, op):
    """`pipeline_events` append-only: rahasia yang lolos tidak bisa dibersihkan.

    Payload memuat dict + list bersarang dengan berbagai bentuk kredensial.
    Setelah disimpan, tidak satu pun nilai mentah boleh tersisa di DB, dan
    struktur/angka harus utuh.
    """
    raw_keys = {
        "anthropic": "sk-ant-api03-" + "Aa1_-" + "Bb2Cc3Dd4Ee5Ff6Gg7Hh8",
        "openai": "sk-proj-" + "Zz9Yy8Xx7Ww6Vv5Uu4Tt3",
        "bearer": "Bearer " + "SUPERSECRET12345",
        "aws": "AKIA" + "ABCDEFGHIJKLMNOP",
        "jwt": "eyJhbGciOiJIUzI1NiJ9.abcdefghij.klmnopqrst",
    }
    payload = {
        "note": f"Authorization: {raw_keys['bearer']}",
        "nested": {
            "keys": [raw_keys["anthropic"], {"inner": raw_keys["openai"]}],
            "aws": raw_keys["aws"],
            "jwt": raw_keys["jwt"],
            "attempt": 3,
            "ok": True,
            "nothing": None,
        },
        "plain": "target app.example.com 200 OK",
    }
    r = env["client"].post("/api/telemetry/event", headers=op, json={
        "agent_id": "worker-n7", "event_type": "tool.result", "payload": payload})
    assert r.status_code == 201, r.text

    stored_text = env["con"].execute(
        "SELECT payload FROM pipeline_events WHERE id = ?", (r.json()["id"],)).fetchone()[0]
    for raw in raw_keys.values():
        # `Bearer <tok>`: yang dicek adalah tokennya, prefiks boleh hilang.
        needle = raw.split(" ", 1)[-1]
        assert needle not in stored_text, "kredensial tersimpan utuh di pipeline_events"

    stored = json.loads(stored_text)
    assert stored["nested"]["attempt"] == 3
    assert stored["nested"]["ok"] is True
    assert stored["nested"]["nothing"] is None
    assert stored["nested"]["keys"][1]["inner"].startswith("<redacted")
    assert stored["plain"] == "target app.example.com 200 OK"


def test_redact_payload_rekursif_tanpa_mengubah_struktur():
    out = redact_payload({"a": ["sk-proj-" + "Aa1Bb2Cc3Dd4Ee5Ff6Gg7Hh8", 5, None],
                          "b": {"c": "Bearer tok123456789"}})
    assert isinstance(out["a"], list) and out["a"][1] == 5 and out["a"][2] is None
    assert out["a"][0] == "<redacted-sk>"
    assert "tok123456789" not in out["b"]["c"]


# --- BUG 3: pola sk- menerima tanda hubung ------------------------------------

def test_redaksi_sk_ant_proj_dan_header_non_standar():
    keys = [
        "sk-ant-api03-" + "Aa1Bb2Cc3Dd4Ee5Ff6Gg7Hh8",
        "sk-proj-" + "Zz9Yy8Xx7Ww6Vv5Uu4Tt3Qq2Pp1",
        "sk-" + "abc123def456ghi789jkl012mno345",
    ]
    contexts = ["x-api-key: {k}", "api-key={k}", "Authorization: Bearer {k}",
                "key={k}", "nilai: {k}"]
    for key in keys:
        for template in contexts:
            out = redact_text(template.format(k=key))
            assert key not in out, f"key bocor pada konteks: {template.split(':')[0]}"
            assert "<redacted" in out


def test_redaksi_tidak_over_match_kata_biasa():
    for text in ("task-management; risk-based; sk- too short; 200 OK; app.example.com",
                 "disk-usage report untuk target skala-besar"):
        assert redact_text(text) == text, f"pola terlalu lebar: {text}"


# --- BUG 4: kill switch benar-benar menghentikan run -------------------------

def _add_run(con, run_id: str, pgid: int | None, status: str = "running") -> None:
    con.execute(
        "INSERT INTO worker_runs (id, target_id, role, status, pgid) VALUES (?, 't1', 'worker', ?, ?)",
        (run_id, status, pgid))
    con.commit()


def test_kill_switch_membunuh_run_running(env, op, monkeypatch):
    calls: list[tuple[int, int]] = []
    fake_killpg = lambda pgid, sig: calls.append((pgid, sig))  # noqa: E731
    monkeypatch.setattr(os, "killpg", fake_killpg, raising=False)

    con = env["con"]
    _add_run(con, "r1", 1111)
    _add_run(con, "r2", 2222)
    _add_run(con, "r3", None)          # pgid NULL: ditandai, tidak disinyal
    _add_run(con, "r4", 4444, status="succeeded")  # bukan running: tidak disentuh

    r = env["client"].post("/api/control/switch", headers=op,
                           json={"key": "kill_switch_active", "value": 1, "confirm": True})
    assert r.status_code == 200, r.text
    assert r.json()["kill_switch_active"] == 1

    assert [pgid for pgid, _sig in calls] == [1111, 2222], "killpg hanya untuk run running ber-pgid"

    rows = {r["id"]: r for r in con.execute(
        "SELECT id, status, end_reason, ended_at FROM worker_runs")}
    for run_id in ("r1", "r2", "r3"):
        assert rows[run_id]["status"] == "killed", run_id
        assert rows[run_id]["end_reason"] == "kill_switch", run_id
        assert rows[run_id]["ended_at"] is not None, run_id
    assert rows["r4"]["status"] == "succeeded"
    assert rows["r4"]["end_reason"] is None

    events = con.execute(
        "SELECT payload FROM pipeline_events WHERE event_type='worker.killed'").fetchall()
    assert len(events) == 3
    reasons = {json.loads(e[0])["reason"] for e in events}
    assert reasons == {"kill_switch"}


def test_kill_switch_nonaktif_tidak_memanggil_killpg(env, op, monkeypatch):
    calls: list[int] = []
    monkeypatch.setattr(os, "killpg", lambda pgid, sig: calls.append(pgid), raising=False)

    con = env["con"]
    _add_run(con, "r1", 1111)

    r = env["client"].post("/api/control/switch", headers=op,
                           json={"key": "kill_switch_active", "value": 0, "confirm": True})
    assert r.status_code == 200, r.text
    assert calls == [], "kill switch 0 tidak boleh menyentuh proses"

    row = con.execute("SELECT status FROM worker_runs WHERE id='r1'").fetchone()
    assert row["status"] == "running"

    # Switch lain (scheduler) juga bukan pemicu kill.
    r = env["client"].post("/api/control/switch", headers=op,
                           json={"key": "scheduler_status", "value": "paused", "confirm": False})
    assert r.status_code == 200, r.text
    assert calls == []
    row = con.execute("SELECT status FROM worker_runs WHERE id='r1'").fetchone()
    assert row["status"] == "running"


def test_kill_switch_tahan_process_lookup_error(env, op, monkeypatch):
    """Proses sudah mati (ProcessLookupError) bukan kegagalan request."""
    def fake_killpg(pgid, sig):
        raise ProcessLookupError(pgid)

    monkeypatch.setattr(os, "killpg", fake_killpg, raising=False)
    _add_run(env["con"], "r-mati", 9999)

    r = env["client"].post("/api/control/switch", headers=op,
                           json={"key": "kill_switch_active", "value": 1, "confirm": True})
    assert r.status_code == 200, r.text
    row = env["con"].execute(
        "SELECT status, end_reason FROM worker_runs WHERE id='r-mati'").fetchone()
    assert row["status"] == "killed"
    assert row["end_reason"] == "kill_switch"
