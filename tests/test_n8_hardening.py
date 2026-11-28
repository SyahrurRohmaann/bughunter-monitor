"""Tes N8: hardening prompt ofensif — rate limit, cap payload, retry, dedup, budget.

Yang dibuktikan:
- prompt worker & worker_prompt.md memuat bagian wajib (pola serangan,
  deteksi anomali, aturan low-noise) — mencegah penghapusan tak sengaja;
- rate limiter menahan http_request yang melebihi 5 req/s per host;
- body http_request oversize ditolak sebelum eksekusi;
- response besar dipotong (truncated=True);
- AgentClient.chat retry pada 429/5xx/timeout, tidak retry 4xx lain;
- ingest finding duplikat (dedup_key sama) ditolak 409;
- exit max_steps mencatat daftar area belum closed.
"""

import json

import httpx
import pytest

import controlplane.db.conn as conn_mod
from controlplane.agent import prompt as prompt_mod
from controlplane.agent.client import AgentClient, ProviderHTTPError, ProviderTimeout
from controlplane.agent.loop import EXIT_STEPS, AgentLoop
from controlplane.agent.tools import (
    HTTP_BODY_MAX_BYTES,
    RESPONSE_MAX_BYTES,
    HostRateLimiter,
    ToolExecContext,
    execute_tool,
    http_request,
)
from controlplane.db import migrate as migrate_mod
from controlplane.db.seed import seed_switches

BASE = "http://fake.local/v1"


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(conn_mod, "DB_PATH", str(tmp_path / "n8.db"))
    conn_mod._local.con = None
    migrate_mod.migrate()
    seed_switches()
    con = conn_mod.get_conn()
    con.execute(
        "INSERT INTO targets (id, program_name, platform, asset_type, primary_host, in_scope_hosts)"
        " VALUES ('t1','Uji','independent','web','app.example.com','[\"*.example.com\"]')")
    con.commit()
    return con


# --- item 7: prompt memuat bagian wajib --------------------------------------

def test_worker_system_prompt_menyertakan_bagian_wajib():
    p = prompt_mod.render_system_prompt("worker")
    for wajib in ("POLA SERANGAN WAJIB DIUJI", "Deteksi anomali", "ATURAN LOW-NOISE",
                  "report_finding", "request_gate"):
        assert wajib in p, f"SYSTEM_PROMPT kehilangan bagian: {wajib}"


def test_worker_prompt_template_menyertakan_bagian_wajib():
    import pathlib
    path = pathlib.Path(prompt_mod.__file__).parent.parent / "orchestrator" / "worker_prompt.md"
    text = path.read_text(encoding="utf-8")
    for wajib in ("Pola serangan wajib diuji", "Deteksi anomali", "Aturan low-noise"):
        assert wajib in text, f"worker_prompt.md kehilangan bagian: {wajib}"


def test_verifier_prompt_tidak_membawa_pola_serangan():
    """Verifier bukan explorer — pola serangan tidak boleh bocor ke verifier."""
    p = prompt_mod.render_system_prompt("verifier")
    assert "POLA SERANGAN" not in p
    assert "ATURAN MUTLAK" in p


# --- item 1: rate limiter -----------------------------------------------------

def test_rate_limiter_menahan_burst_per_host():
    limiter = HostRateLimiter(rate=5)
    start = __import__("time").monotonic()
    for _ in range(10):  # capacity 5, 5 berikutnya harus menunggu
        limiter.acquire("app.example.com")
    elapsed = __import__("time").monotonic() - start
    assert elapsed >= 0.5, f"10 request pada rate 5/s harus butuh >= 0.5 dtk, dapat {elapsed:.3f}"


def test_rate_limiter_per_host_independen():
    limiter = HostRateLimiter(rate=1000)
    for _ in range(5):
        limiter.acquire("a.example.com")
        limiter.acquire("b.example.com")  # host lain: bucket terpisah, tak menunggu


def test_execute_tool_memakai_rate_limiter(db, monkeypatch):
    monkeypatch.setattr("controlplane.agent.tools.time.sleep", lambda s: None)
    calls = []

    def fake_http(args, ctx):
        calls.append(args["url"])
        return "OK"

    ctx = ToolExecContext(in_scope_hosts=["*.example.com"],
                          executors={"http_request": fake_http},
                          rate_limiter=HostRateLimiter(rate=1000))
    for i in range(3):
        outcome = execute_tool("http_request",
                               {"method": "GET", "url": f"https://app.example.com/{i}"}, ctx)
        assert not outcome.is_error
    assert len(calls) == 3


# --- item 2: cap body & response ----------------------------------------------

def test_http_request_body_oversize_ditolak_sebelum_eksekusi(db):
    called = []

    def fake_http(args, ctx):
        called.append(1)
        return "OK"

    ctx = ToolExecContext(in_scope_hosts=["*.example.com"],
                          executors={"http_request": fake_http})
    outcome = execute_tool("http_request", {
        "method": "POST", "url": "https://app.example.com/x",
        "body": "A" * (HTTP_BODY_MAX_BYTES + 1),
    }, ctx)
    assert outcome.is_error
    assert "body terlalu besar" in outcome.content
    assert called == [], "executor tidak boleh jalan untuk body oversize"


def test_http_request_response_besar_dipotong(monkeypatch):
    big = "X" * (RESPONSE_MAX_BYTES + 10_000)

    def handler(request):
        return httpx.Response(200, text=big)

    real_client_cls = httpx.Client
    monkeypatch.setattr(httpx, "Client",
                        lambda **kw: real_client_cls(transport=httpx.MockTransport(handler), **kw))

    ctx = ToolExecContext(in_scope_hosts=["*.example.com"],
                          executors={"http_request": http_request})
    outcome = execute_tool("http_request",
                           {"method": "GET", "url": "https://app.example.com/big"}, ctx)
    assert outcome.truncated is True
    assert len(outcome.content.encode("utf-8")) < RESPONSE_MAX_BYTES + 4096


# --- item 3: retry provider ----------------------------------------------------

def _client_with_handler(handler, retries=3):
    import controlplane.agent.client as client_mod
    return AgentClient(base_url=BASE, model_id="test", api_key="sk-uji",
                       transport=httpx.MockTransport(handler),
                       timeout_s=5), client_mod


def test_chat_retry_pada_429_lalu_sukses(monkeypatch):
    sleeps = []
    monkeypatch.setattr("controlplane.agent.client.time.sleep", lambda s: sleeps.append(s))
    state = {"n": 0}

    def handler(request):
        state["n"] += 1
        if state["n"] < 3:
            return httpx.Response(429)
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": "ok"},
                         "finish_reason": "stop"}]})

    client, _ = _client_with_handler(handler)
    result = client.chat([{"role": "user", "content": "hi"}])
    assert result.content == "ok"
    assert state["n"] == 3
    assert len(sleeps) == 2


def test_chat_tidak_retry_4xx_lain(monkeypatch):
    sleeps = []
    monkeypatch.setattr("controlplane.agent.client.time.sleep", lambda s: sleeps.append(s))
    state = {"n": 0}

    def handler(request):
        state["n"] += 1
        return httpx.Response(401)

    client, _ = _client_with_handler(handler)
    with pytest.raises(ProviderHTTPError) as exc:
        client.chat([{"role": "user", "content": "hi"}])
    assert exc.value.status == 401
    assert state["n"] == 1
    assert sleeps == []


def test_chat_retry_timeout_lalu_sukses(monkeypatch):
    sleeps = []
    monkeypatch.setattr("controlplane.agent.client.time.sleep", lambda s: sleeps.append(s))
    state = {"n": 0}

    def handler(request):
        state["n"] += 1
        if state["n"] == 1:
            raise httpx.ConnectTimeout("blip")
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": "ok"},
                         "finish_reason": "stop"}]})

    client, _ = _client_with_handler(handler)
    result = client.chat([{"role": "user", "content": "hi"}])
    assert result.content == "ok"
    assert state["n"] == 2


def test_chat_habis_retry_melempar_error_terakhir(monkeypatch):
    monkeypatch.setattr("controlplane.agent.client.time.sleep", lambda s: None)

    def handler(request):
        return httpx.Response(503)

    client, _ = _client_with_handler(handler)
    with pytest.raises(ProviderHTTPError) as exc:
        client.chat([{"role": "user", "content": "hi"}])
    assert exc.value.status == 503


def test_retryable_klasifikasi():
    from controlplane.agent.client import _retryable
    assert _retryable(ProviderHTTPError(429)) is True
    assert _retryable(ProviderHTTPError(502)) is True
    assert _retryable(ProviderHTTPError(401)) is False
    assert _retryable(ProviderTimeout("x")) is True


# --- item 4: dedup finding ------------------------------------------------------

@pytest.fixture()
def api_client(db):
    from fastapi.testclient import TestClient

    from controlplane.api import auth
    from controlplane.api.main import create_app
    token, _ = auth.create_token(name="uji-worker", role="worker")
    return TestClient(create_app()), {"Authorization": f"Bearer {token}"}


def test_ingest_dedup_key_sama_ditolak_409(api_client):
    client, headers = api_client
    body = {"target_id": "t1", "title": "IDOR", "bug_class": "idor",
            "severity": "high", "poc_markdown": "poc",
            "dedup_key": "app.example.com|/api/user|user_id"}
    r1 = client.post("/api/findings/ingest", json=body, headers=headers)
    assert r1.status_code == 201
    r2 = client.post("/api/findings/ingest", json={**body, "title": "IDOR lagi"}, headers=headers)
    assert r2.status_code == 409
    assert r2.json()["error"]["code"] == "duplicate_finding"


def test_ingest_tanpa_dedup_key_tetap_masuk(api_client):
    client, headers = api_client
    body = {"target_id": "t1", "title": "XSS", "bug_class": "xss",
            "severity": "low", "poc_markdown": "poc"}
    r1 = client.post("/api/findings/ingest", json=body, headers=headers)
    r2 = client.post("/api/findings/ingest", json={**body, "title": "XSS 2"}, headers=headers)
    assert r1.status_code == 201 and r2.status_code == 201


def test_ingest_dedup_key_bedah_class_tetap_masuk(api_client):
    client, headers = api_client
    body = {"target_id": "t1", "title": "A", "bug_class": "idor",
            "severity": "high", "poc_markdown": "p", "dedup_key": "k1"}
    r1 = client.post("/api/findings/ingest", json=body, headers=headers)
    r2 = client.post("/api/findings/ingest", json={**body, "bug_class": "ssrf", "title": "B"},
                     headers=headers)
    assert r1.status_code == 201 and r2.status_code == 201


# --- item 5: max_steps mencatat area pending ------------------------------------

def _assistant_call(name, args, call_id="c1"):
    return {"choices": [{"message": {"role": "assistant", "tool_calls": [
        {"id": call_id, "type": "function",
         "function": {"name": name, "arguments": json.dumps(args)}}]},
        "finish_reason": "tool_calls"}]}


def test_max_steps_habis_mencatat_area_pending(db):
    db.execute("INSERT INTO worker_runs (id, target_id, role, status) VALUES ('r1','t1','worker','running')")
    db.execute("INSERT INTO target_areas (id, target_id, scope, bug_classes, status, verdict) VALUES"
               " ('a1','t1','app.example.com/*','[]','pending',NULL),"
               " ('a2','t1','api.example.com/*','[]','closed','ok')")
    db.commit()

    class FakeClient:
        model_id = "test"
        def chat(self, messages, tools, **kw):
            from controlplane.agent.client import ChatResult, ToolCall
            call = ToolCall(id=f"c{len(messages)}", name="heartbeat", arguments={}, raw_arguments="{}")
            return ChatResult(content="lanjut", tool_calls=[call], finish_reason="tool_calls")

    loop = AgentLoop(run_id="r1", target_id="t1", client=FakeClient(), con=db,
                     in_scope_hosts=["*.example.com"], max_steps=2)
    code = loop.run()
    assert code == EXIT_STEPS
    rows = db.execute(
        "SELECT payload FROM pipeline_events WHERE event_type='agent.step'"
        " AND payload LIKE '%max_steps%'"
    ).fetchall()
    assert rows, "event max_steps wajib ada"
    payload = json.loads(rows[-1]["payload"])
    assert payload["stopped"] == "max_steps"
    pending_ids = [a["id"] for a in payload["areas_pending"]]
    assert "a1" in pending_ids and "a2" not in pending_ids


# --- item 6: default budget ------------------------------------------------------

def test_default_budget_dinaikkan():
    from controlplane.agent.loop import DEFAULT_MAX_STEPS
    from controlplane.orchestrator.spawn import spawn_worker
    assert DEFAULT_MAX_STEPS >= 180
    import inspect
    assert inspect.signature(spawn_worker).parameters["run_budget_s"].default >= 3600
