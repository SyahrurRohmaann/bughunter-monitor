"""Tes N19: auto-compact konteks agent loop.

Invarian: system + task tetap utuh, tail tetap utuh, hanya riwayat tengah
yang diringkas; di bawah batas transkrip tidak berubah; limit 0 = nonaktif.
"""

from __future__ import annotations

import controlplane.db.conn as conn_mod
from controlplane.agent import loop as loop_mod
from controlplane.agent.loop import AgentLoop
from controlplane.db import migrate as migrate_mod


def _loop(monkeypatch, tmp_path, limit, keep_tail=6):
    db = tmp_path / "control_n19.db"
    monkeypatch.setattr(conn_mod, "DB_PATH", str(db))
    conn_mod._local.con = None
    migrate_mod.migrate()
    monkeypatch.setattr(loop_mod, "CONTEXT_TOKEN_LIMIT", limit)
    monkeypatch.setattr(loop_mod, "CONTEXT_KEEP_TAIL", keep_tail)
    con = conn_mod.get_conn()
    con.execute(
        "INSERT INTO targets (id, program_name, platform, asset_type,"
        " primary_host, in_scope_hosts, login_required) VALUES"
        " ('t19','T19','bugcrowd','web','a.com','[\"a.com\"]',0)")
    con.commit()
    return AgentLoop(run_id="run-n19", target_id="t19", client=object(), con=con)


def _bulk(n):
    msgs = [{"role": "system", "content": "SYS"},
            {"role": "user", "content": "TASK"}]
    for i in range(n):
        msgs.append({"role": "assistant", "content": "x" * 400,
                     "tool_calls": [{"id": f"c{i}", "type": "function",
                                     "function": {"name": "run_tool",
                                                  "arguments": "{}"}}]})
        msgs.append({"role": "tool", "tool_call_id": f"c{i}",
                     "content": "y" * 3600})
    return msgs


def test_di_bawah_batas_tidak_diubah(monkeypatch, tmp_path):
    lp = _loop(monkeypatch, tmp_path, limit=1_000_000)
    msgs = _bulk(3)
    assert lp._maybe_compact(msgs, 0) is msgs
    assert lp._estimate_tokens(msgs) > 0


def test_di_atas_batas_dipangkas_tapi_head_dan_tail_utuh(monkeypatch, tmp_path):
    lp = _loop(monkeypatch, tmp_path, limit=1000, keep_tail=4)
    msgs = _bulk(10)
    before = len(msgs)
    out = lp._maybe_compact(msgs, 1)
    assert len(out) < before
    assert out[0] == {"role": "system", "content": "SYS"}
    assert out[1] == {"role": "user", "content": "TASK"}
    assert out[-4:] == msgs[-4:]
    assert any("KONTEKS DIPANGKAS OTOMATIS" in str(m.get("content"))
               for m in out)
    assert lp._estimate_tokens(out) < lp._estimate_tokens(msgs)


def test_limit_nol_nonaktif(monkeypatch, tmp_path):
    lp = _loop(monkeypatch, tmp_path, limit=0)
    msgs = _bulk(10)
    assert lp._maybe_compact(msgs, 0) is msgs


def test_transkrip_pendek_tidak_dipangkas(monkeypatch, tmp_path):
    lp = _loop(monkeypatch, tmp_path, limit=10, keep_tail=6)
    msgs = [{"role": "system", "content": "S"}, {"role": "user", "content": "T"}]
    assert lp._maybe_compact(msgs, 0) is msgs


def test_compaction_menulis_event(monkeypatch, tmp_path):
    lp = _loop(monkeypatch, tmp_path, limit=1000, keep_tail=4)
    lp._maybe_compact(_bulk(10), 2)
    lp._commit()
    row = lp.con.execute(
        "SELECT payload FROM pipeline_events WHERE event_type='agent.step'"
        " ORDER BY rowid DESC LIMIT 5").fetchall()
    assert any("compacted" in (r["payload"] or "") for r in row)


def test_context_token_limit_snapshot_menimpa_env(monkeypatch, tmp_path):
    # N21: limit dari snapshot (context_length x ratio) dipakai, bukan env.
    lp = _loop(monkeypatch, tmp_path, limit=1_000_000)
    lp.context_token_limit = 1000
    msgs = _bulk(10)
    out = lp._maybe_compact(msgs, 1)
    assert len(out) < len(msgs)


def test_context_token_limit_none_pakai_env(monkeypatch, tmp_path):
    lp = _loop(monkeypatch, tmp_path, limit=1000)
    lp.context_token_limit = None
    msgs = _bulk(10)
    assert len(lp._maybe_compact(msgs, 1)) < len(msgs)
