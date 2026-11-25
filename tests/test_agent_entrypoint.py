"""Tes entry point agent (``python -m controlplane.agent.loop``).

Membuktikan bahwa runtime benar-benar tersambung: konteks dibaca dari DB,
klien dibangun dari snapshot run, dan exit code ditulis balik ke
``worker_runs``. Tidak ada jaringan nyata, tidak ada proses nyata.
"""

import json

import pytest

import controlplane.db.conn as conn_mod
from controlplane.agent import loop as agent_loop
from controlplane.agent.client import AgentClient
from controlplane.db import migrate as migrate_mod
from controlplane.db.seed import seed_switches

SECRET = "sk-rahasia-entrypoint-123456"


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(conn_mod, "DB_PATH", str(tmp_path / "main.db"))
    conn_mod._local.con = None
    migrate_mod.migrate()
    seed_switches()
    con = conn_mod.get_conn()
    con.execute(
        "INSERT INTO targets (id, program_name, platform, asset_type, primary_host, in_scope_hosts)"
        " VALUES ('t1','Uji','independent','web','app.example.com','[\"*.example.com\"]')")
    con.commit()
    return con


def _seed_provider(con, api_key_ref: str = "/tmp/tidak-dibaca.key"):
    con.execute(
        "INSERT INTO model_providers (id, name, base_url, api_key_ref, api_mode)"
        " VALUES ('p1','uji','http://fake.local/v1',?, 'chat_completions')", (api_key_ref,))
    con.execute(
        "INSERT INTO role_settings (role, provider_id, model_id, temperature, max_steps)"
        " VALUES ('worker','p1','model-uji',0.1,5)")
    con.commit()


def _seed_run(con, run_id="run1", with_snapshot=True):
    if with_snapshot:
        cfg = json.dumps({"model_id": "model-uji", "max_steps": 5, "temperature": 0.1,
                          "base_url": "http://fake.local/v1", "api_mode": "chat_completions"})
        con.execute(
            "INSERT INTO worker_runs (id,target_id,role,status,provider_id,model_id,agent_config)"
            " VALUES (?,?,?,'running','p1','model-uji',?)", (run_id, "t1", "worker", cfg))
    else:
        con.execute(
            "INSERT INTO worker_runs (id,target_id,role,status)"
            " VALUES (?,?,?,'running')", (run_id, "t1", "worker"))
    con.commit()


def test_loads_context_from_db(db):
    _seed_provider(db)
    _seed_run(db)
    ctx = agent_loop._load_run_context(db, "run1")

    assert ctx["target_id"] == "t1"
    assert ctx["in_scope_hosts"] == ["*.example.com"]
    assert ctx["model_id"] == "model-uji"
    assert ctx["max_steps"] == 5
    assert ctx["provider"]["base_url"] == "http://fake.local/v1"


def test_missing_run_is_handled(db):
    with pytest.raises(LookupError):
        agent_loop._load_run_context(db, "tidak-ada")


def test_build_client_uses_api_key_ref_not_env(db, monkeypatch):
    """Key dibaca dari file, bukan env (aturan keras #6)."""
    monkeypatch.setenv("OPENAI_API_KEY", "env-tidak-boleh-dipakai")
    _seed_provider(db, api_key_ref="/tmp/x.key")
    _seed_run(db)
    ctx = agent_loop._load_run_context(db, "run1")
    client = agent_loop._build_client(ctx)

    assert isinstance(client, AgentClient)
    assert client._api_key_ref == "/tmp/x.key"
    assert client._api_key is None, "key tidak boleh diambil dari env"


def test_build_client_rejects_missing_provider(db):
    _seed_run(db, with_snapshot=False)
    ctx = agent_loop._load_run_context(db, "run1")
    with pytest.raises(LookupError):
        agent_loop._build_client(ctx)


def test_main_runs_loop_and_closes_run(db, monkeypatch):
    """Entry point nyata: loop jalan, exit code ditulis ke worker_runs."""
    _seed_provider(db)
    _seed_run(db)

    def fake_chat(self, messages, tools=None, **kw):
        from controlplane.agent.client import ChatResult, ToolCall
        return ChatResult(content=None, finish_reason="tool_calls",
                          tool_calls=[ToolCall(id="c1", name="finish",
                                               arguments={"summary": "selesai"},
                                               raw_arguments='{"summary":"selesai"}')])

    monkeypatch.setattr(AgentClient, "chat", fake_chat)
    code = agent_loop.main(["--run-id", "run1"])

    assert code == agent_loop.EXIT_OK
    row = db.execute("SELECT status, exit_code FROM worker_runs WHERE id='run1'").fetchone()
    assert row["status"] == "succeeded"
    assert row["exit_code"] == 0


def test_main_without_provider_fails_cleanly(db):
    """Tanpa snapshot provider, run ditutup gagal — bukan menggantung."""
    _seed_run(db, with_snapshot=False)
    code = agent_loop.main(["--run-id", "run1"])

    assert code == agent_loop.EXIT_STEPS
    row = db.execute("SELECT status FROM worker_runs WHERE id='run1'").fetchone()
    assert row["status"] == "failed"


def test_main_unknown_run_is_not_crash(db):
    code = agent_loop.main(["--run-id", "tidak-ada"])
    assert code == agent_loop.EXIT_STEPS


def test_main_writes_scope_violation_exit(db, monkeypatch):
    """Pelanggaran scope dari provider nyata->exit 20 dan run ditutup failed."""
    _seed_provider(db)
    _seed_run(db)

    calls = []

    def fake_chat(self, messages, tools=None, **kw):
        from controlplane.agent.client import ChatResult, ToolCall
        return ChatResult(content=None, finish_reason="tool_calls",
                          tool_calls=[ToolCall(id="c1", name="run_tool",
                                               arguments={"tool": "nuclei",
                                                          "target_host": "evil.com"},
                                               raw_arguments='{}')])

    def spy_exec(args, ctx):
        calls.append(args)
        return "seharusnya tidak jalan"

    monkeypatch.setattr(AgentClient, "chat", fake_chat)
    monkeypatch.setattr(agent_loop, "run_binary", spy_exec)

    code = agent_loop.main(["--run-id", "run1"])

    assert code == agent_loop.EXIT_SCOPE == 20
    assert calls == [], "tool di luar scope tidak boleh dieksekusi"
    row = db.execute("SELECT status, exit_code FROM worker_runs WHERE id='run1'").fetchone()
    assert row["status"] == "failed"
    assert row["exit_code"] == 20


def test_secret_never_reaches_db_through_entrypoint(db, monkeypatch):
    """Key dari file tidak boleh muncul di transkrip maupun event."""
    _seed_provider(db)
    _seed_run(db)

    def fake_chat(self, messages, tools=None, **kw):
        from controlplane.agent.client import ChatResult, ToolCall
        return ChatResult(content=None, finish_reason="tool_calls",
                          tool_calls=[ToolCall(id="c1", name="finish",
                                               arguments={"summary": "ok"},
                                               raw_arguments="{}")])

    monkeypatch.setattr(AgentClient, "chat", fake_chat)
    agent_loop.main(["--run-id", "run1"])

    for table in ("pipeline_events", "agent_messages", "tool_invocations", "worker_runs"):
        for row in db.execute(f"SELECT * FROM {table}"):
            dumped = json.dumps(dict(row), default=str)
            assert SECRET not in dumped
            assert "api_key" not in dumped.lower() or "provider" in dumped.lower()
