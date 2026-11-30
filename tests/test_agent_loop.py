"""Tes loop agent end-to-end (TN1.4, TN1.8).

Provider adalah server tiruan lewat ``httpx.MockTransport`` yang mengembalikan
``tool_calls`` terprogram. Tidak ada jaringan nyata, tidak ada toolchain nyata.

Yang dibuktikan:
- transkrip ``agent_messages`` lengkap dan ``seq`` berurutan;
- ``tool_invocations`` terisi dengan ``in_scope`` yang benar;
- exit code sesuai kontrak (0/10/20/30);
- pelanggaran scope menghentikan run **tanpa** memanggil executor.
"""

import json

import httpx
import pytest

import controlplane.db.conn as conn_mod
from controlplane.agent.client import AgentClient
from controlplane.agent.loop import (
    EXIT_GATE,
    EXIT_OK,
    EXIT_SCOPE,
    EXIT_STEPS,
    AgentLoop,
)
from controlplane.db import migrate as migrate_mod
from controlplane.db.seed import seed_switches

BASE = "http://fake.local/v1"


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(conn_mod, "DB_PATH", str(tmp_path / "agent.db"))
    conn_mod._local.con = None
    migrate_mod.migrate()
    seed_switches()
    con = conn_mod.get_conn()
    con.execute(
        "INSERT INTO targets (id, program_name, platform, asset_type, primary_host, in_scope_hosts)"
        " VALUES ('t1','Uji','independent','web','app.example.com','[\"*.example.com\"]')"
    )
    con.commit()
    return con


def _seed_run(con, run_id="r1"):
    con.execute("INSERT INTO worker_runs (id, target_id, role, status) VALUES (?,?,?,'running')",
                (run_id, "t1", "worker"))
    con.commit()


def _client(responses):
    """Provider tiruan: kembalikan respons berurutan, ulangi yang terakhir."""
    seq = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        payload = seq.pop(0) if len(seq) > 1 else seq[0]
        return httpx.Response(200, json=payload)

    return AgentClient(base_url=BASE, model_id="test", api_key="sk-uji",
                       transport=httpx.MockTransport(handler))


def _tool_call(name, args, call_id="c1"):
    return {
        "id": call_id, "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }


def _assistant(tool_calls=None, content=None, finish="tool_calls"):
    msg = {"role": "assistant", "content": content}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return {"choices": [{"message": msg, "finish_reason": finish}]}


def _loop(db, client, run_id="r1", **kw):
    return AgentLoop(run_id=run_id, target_id="t1", client=client, con=db,
                     in_scope_hosts=["*.example.com"], **kw)


def test_finish_exits_zero_and_writes_transcript(db):
    _seed_run(db)
    client = _client([_assistant([_tool_call("finish", {"summary": "selesai"})])])
    code = _loop(db, client).run()

    assert code == EXIT_OK
    rows = db.execute("SELECT seq, role FROM agent_messages WHERE run_id='r1' ORDER BY seq").fetchall()
    seqs = [r["seq"] for r in rows]
    assert seqs == list(range(len(seqs))), "seq harus 0..N tanpa lompatan"
    roles = [r["role"] for r in rows]
    assert roles[0] == "system" and roles[1] == "user"
    assert "assistant" in roles and "tool" in roles


def test_tool_invocation_recorded_in_scope(db):
    _seed_run(db)

    def scan(args, ctx):
        return "nuclei: 3 findings"

    client = _client([
        _assistant([_tool_call("run_tool", {"tool": "nuclei", "target_host": "app.example.com"})]),
        _assistant([_tool_call("finish", {"summary": "ok"}, call_id="c2")]),
    ])
    code = _loop(db, client, executors={"run_tool": scan}).run()

    assert code == EXIT_OK
    row = db.execute(
        "SELECT tool_name, in_scope, exit_code FROM tool_invocations WHERE run_id='r1'"
        " AND tool_name='run_tool'").fetchone()
    assert row["in_scope"] == 1


def test_scope_violation_exits_20_without_calling_tool(db):
    """Hard rule #5 lewat loop: executor NOL panggilan, exit 20, event tercatat."""
    _seed_run(db)
    calls = []

    def scan(args, ctx):
        calls.append(args)
        return "seharusnya tidak pernah jalan"

    client = _client([
        _assistant([_tool_call("run_tool", {"tool": "nuclei", "target_host": "evil.com"})]),
    ])
    code = _loop(db, client, executors={"run_tool": scan}).run()

    assert code == EXIT_SCOPE == 20
    assert calls == [], "tool di luar scope tidak boleh dieksekusi"

    row = db.execute(
        "SELECT in_scope, exit_code FROM tool_invocations WHERE run_id='r1'"
        " AND tool_name='run_tool'").fetchone()
    assert row["in_scope"] == 0
    assert row["exit_code"] is None, "in_scope=0 wajib exit_code NULL (DB CHECK)"

    ev = db.execute(
        "SELECT severity FROM pipeline_events WHERE event_type='scope.violation'").fetchone()
    assert ev is not None and ev["severity"] == "error"


def test_request_gate_exits_10(db):
    _seed_run(db)
    client = _client([
        _assistant([_tool_call("request_gate",
                               {"gate_name": "captcha", "required_action": "manual_token_input"})]),
    ])
    code = _loop(db, client).run()
    assert code == EXIT_GATE == 10


def test_max_steps_exits_30(db):
    _seed_run(db)
    # Model terus meminta tool yang tidak berbahaya sampai langkah habis.
    client = _client([_assistant([_tool_call("list_areas", {})])])
    code = _loop(db, client, max_steps=3, executors={"list_areas": lambda a, c: "[]"}).run()
    assert code == EXIT_STEPS == 30


def test_provider_error_exits_30(db):
    _seed_run(db)

    def handler(request):
        return httpx.Response(503, json={"error": "down"})

    client = AgentClient(base_url=BASE, model_id="test", api_key="sk-uji",
                         transport=httpx.MockTransport(handler))
    code = _loop(db, client).run()
    assert code == EXIT_STEPS


def test_key_never_appears_in_db_or_events(db):
    """Aturan keras #6: key tidak boleh masuk DB maupun payload event."""
    _seed_run(db)
    secret = "sk-sangat-rahasia-999888777"
    client = AgentClient(base_url=BASE, model_id="test", api_key=secret,
                         transport=httpx.MockTransport(
                             lambda r: httpx.Response(200, json=_assistant(
                                 [_tool_call("finish", {"summary": "ok"})]))))
    _loop(db, client).run()

    for table in ("pipeline_events", "agent_messages", "tool_invocations"):
        for row in db.execute(f"SELECT * FROM {table}"):
            assert secret not in json.dumps(dict(row), default=str)


def test_no_tool_calls_ends_run_cleanly(db):
    _seed_run(db)
    client = _client([_assistant(content="selesai tanpa tool", finish="stop")])
    code = _loop(db, client).run()
    assert code == EXIT_OK


# --- N25: resume run yang sama tidak melanggar UNIQUE(run_id, seq) -----------

def test_resume_run_sama_lanjut_seq_tanpa_bentrok(db):
    _seed_run(db)
    client1 = _client([_assistant([_tool_call("finish", {"summary": "tes1"})])])
    assert _loop(db, client1).run() == EXIT_OK
    first_max = db.execute(
        "SELECT MAX(seq) FROM agent_messages WHERE run_id='r1'").fetchone()[0]
    assert first_max is not None

    # Spawn ulang run_id yang sama (retry) harus meneruskan seq, bukan mulai 0.
    client2 = _client([_assistant([_tool_call("finish", {"summary": "tes2"})])])
    assert _loop(db, client2).run() == EXIT_OK

    seqs = [r["seq"] for r in db.execute(
        "SELECT seq FROM agent_messages WHERE run_id='r1' ORDER BY seq").fetchall()]
    assert len(seqs) == len(set(seqs)), "seq tidak boleh duplikat"
    assert seqs == list(range(len(seqs))), "seq tetap kontigu setelah resume"


def test_resume_run_sama_tool_seq_lanjut(db):
    _seed_run(db)
    call = _tool_call("http_request", {"method": "GET", "url": "https://app.example.com/"})
    client1 = _client([_assistant([call]), _assistant([_tool_call("finish", {"summary": "ok"})])])
    assert _loop(db, client1).run() == EXIT_OK

    client2 = _client([_assistant([_tool_call("finish", {"summary": "ok2"})])])
    assert _loop(db, client2).run() == EXIT_OK
    tseqs = [r["seq"] for r in db.execute(
        "SELECT seq FROM tool_invocations WHERE run_id='r1' ORDER BY seq").fetchall()]
    assert len(tseqs) == len(set(tseqs)), "tool seq tidak boleh duplikat"


# --- N26: gateway membalas JSON + trailing penanda SSE `data: [DONE]` --------

def test_provider_json_dengan_trailing_done_marker(db):
    """9router mengembalikan JSON utuh + `data: [DONE]` (text/event-stream)."""
    _seed_run(db)
    body = _assistant([_tool_call("finish", {"summary": "ok"})])
    raw = json.dumps(body) + "data: [DONE]"

    def handler(request):
        return httpx.Response(200, text=raw,
                              headers={"content-type": "text/event-stream"})

    client = AgentClient(base_url=BASE, model_id="test", api_key="sk-uji",
                         transport=httpx.MockTransport(handler))
    assert _loop(db, client).run() == EXIT_OK
    roles = [r["role"] for r in db.execute(
        "SELECT role FROM agent_messages WHERE run_id='r1' ORDER BY seq").fetchall()]
    assert "tool" in roles


def test_provider_sse_murni_delta_content(db):
    """Gateway streaming murni: rangkum delta content menjadi satu pesan."""
    _seed_run(db)
    def handler(request):
        lines = [
            'data: {"choices":[{"delta":{"content":"halo "}}]}',
            'data: {"choices":[{"delta":{"content":"dunia"},"finish_reason":"stop"}]}',
            "data: [DONE]",
        ]
        return httpx.Response(200, text="\n".join(lines),
                              headers={"content-type": "text/event-stream"})

    client = AgentClient(base_url=BASE, model_id="test", api_key="sk-uji",
                         transport=httpx.MockTransport(handler))
    # Tanpa tool_calls, model dianggap selesai -> EXIT_OK.
    assert _loop(db, client).run() == EXIT_OK
    last = db.execute(
        "SELECT content FROM agent_messages WHERE run_id='r1' AND role='assistant'"
        " ORDER BY seq DESC LIMIT 1").fetchone()
    assert last["content"] == "halo dunia"


# --- N30: executor worker report_finding/finish/gate/heartbeat ----------------

def _run_with_tools(db, tool_calls, finish_summary="selesai", seed=True):
    """Model memanggil tool_calls lalu finish; kembalikan (exit_code, loop)."""
    if seed:
        _seed_run(db)
    conv = [_assistant(tool_calls)]
    if not any(tc["function"]["name"] == "finish" for tc in tool_calls):
        conv.append(_assistant([_tool_call("finish", {"summary": finish_summary}, "c2")]))
    client = _client(conv)
    loop = _loop(db, client)
    return loop.run(), loop


def test_report_finding_menyimpan_draft(db):
    call = _tool_call("report_finding", {
        "title": "Reflected XSS di /search", "bug_class": "xss",
        "severity": "medium", "poc_markdown": "GET /search?q=<script>",
        "raw_request_response": "GET /search?q=<script>alert(1)</script>"})
    code, _ = _run_with_tools(db, [call])
    assert code == EXIT_OK
    row = db.execute(
        "SELECT title, status, bug_class, severity FROM findings WHERE target_id='t1'"
    ).fetchone()
    assert row is not None
    assert row["status"] == "draft"
    assert row["bug_class"] == "xss" and row["severity"] == "medium"


def test_report_finding_severity_tidak_sah_ditolak(db):
    call = _tool_call("report_finding", {
        "title": "x", "bug_class": "xss", "severity": "kritis",
        "poc_markdown": "x"})
    code, _ = _run_with_tools(db, [call])
    # Tool gagal tapi run lanjut sampai finish -> EXIT_OK, tanpa finding.
    assert code == EXIT_OK
    assert db.execute("SELECT COUNT(*) FROM findings").fetchone()[0] == 0


def test_report_finding_dedup_key_menolak_duplikat(db):
    args = {"title": "dup", "bug_class": "xss", "severity": "low",
            "poc_markdown": "x", "dedup_key": "k1"}
    _run_with_tools(db, [_tool_call("report_finding", args)])
    db.execute("UPDATE worker_runs SET status='running' WHERE id='r1'")
    db.commit()
    # Panggilan kedua dengan dedup_key sama -> error tool, tidak menambah baris.
    _run_with_tools(db, [_tool_call("report_finding", args)], seed=False)
    assert db.execute("SELECT COUNT(*) FROM findings").fetchone()[0] == 1


def test_request_gate_membuat_gate_dan_exit_gate(db):
    call = _tool_call("request_gate", {
        "gate_name": "registration_captcha",
        "required_action": "manual_token_input",
        "context_data": {"url": "https://app.example.com/signup"}})
    code, _ = _run_with_tools(db, [call])
    assert code == EXIT_GATE
    gate = db.execute(
        "SELECT status, gate_name, required_action FROM gate_approvals"
        " WHERE target_id='t1'").fetchone()
    assert gate is not None and gate["status"] == "pending"
    assert gate["gate_name"] == "registration_captcha"


def test_request_gate_idempotent_pending(db):
    args = {"gate_name": "g", "required_action": "approve_scope"}
    _run_with_tools(db, [_tool_call("request_gate", args)])
    db.execute("UPDATE worker_runs SET status='running' WHERE id='r1'")
    db.commit()
    _run_with_tools(db, [_tool_call("request_gate", args)], seed=False)
    n = db.execute("SELECT COUNT(*) FROM gate_approvals WHERE target_id='t1'").fetchone()[0]
    assert n == 1


def test_heartbeat_memperbarui_run(db):
    call = _tool_call("heartbeat", {"note": "masih hidup"})
    code, _ = _run_with_tools(db, [call])
    assert code == EXIT_OK
    hb = db.execute(
        "SELECT last_heartbeat_at FROM worker_runs WHERE id='r1'").fetchone()[0]
    assert hb is not None


def test_finish_mencatat_task_completed(db):
    call = _tool_call("finish", {"summary": "audit selesai tanpa temuan"})
    code, _ = _run_with_tools(db, [call])
    assert code == EXIT_OK
    ev = db.execute(
        "SELECT payload FROM pipeline_events WHERE run_id='r1' AND event_type='task.completed'"
    ).fetchone()
    assert ev is not None and "audit selesai" in ev["payload"]


# --- N33: retry transien model (503/429) tidak mengakhiri run ----------------

def test_model_503_retry_lalu_sukses(db, monkeypatch):
    """503 sesaat di-retry (client atau loop); run tetap selesai (bukan exit 30)."""
    _seed_run(db)
    responses = [503, _assistant([_tool_call("finish", {"summary": "ok"})])]

    def handler(request):
        status = responses.pop(0) if len(responses) > 1 else responses[0]
        if status == 503:
            return httpx.Response(503, json={"error": "upstream"})
        return httpx.Response(200, json=status)

    client = AgentClient(base_url=BASE, model_id="test", api_key="sk-uji",
                         transport=httpx.MockTransport(handler))
    import controlplane.agent.loop as loop_mod
    monkeypatch.setattr(loop_mod.time, "sleep", lambda *_: None)
    monkeypatch.setattr(loop_mod, "MODEL_CALL_ATTEMPTS", 3)
    assert _loop(db, client).run() == EXIT_OK
    done = db.execute(
        "SELECT COUNT(*) FROM pipeline_events WHERE run_id='r1'"
        " AND event_type='task.completed'").fetchone()[0]
    assert done == 1  # run tetap selesai walau ada 503 sesaat


def test_model_4xx_permanen_tidak_diretry(db, monkeypatch):
    """401 permanen: tidak diulang, run berhenti exit 30."""
    _seed_run(db)
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(401, json={"error": "unauthorized"})

    client = AgentClient(base_url=BASE, model_id="test", api_key="sk-uji",
                         transport=httpx.MockTransport(handler))
    import controlplane.agent.loop as loop_mod
    monkeypatch.setattr(loop_mod, "MODEL_CALL_ATTEMPTS", 3)
    assert _loop(db, client).run() == EXIT_STEPS
    assert len(calls) == 1  # tidak di-retry untuk 4xx
