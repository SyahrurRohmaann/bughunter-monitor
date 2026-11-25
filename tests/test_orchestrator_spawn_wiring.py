"""Tes sambungan orchestrator -> spawn -> agent runtime.

Celah yang ditutup: sebelum ini ``tick()`` mengklaim target lalu berhenti,
sehingga target menjadi ``active`` tanpa proses apa pun dan menggantung
selamanya. Tes M4 tidak menangkapnya karena menguji ``spawn_worker`` terpisah
dari ``tick()``.
"""


import pytest

import controlplane.db.conn as conn_mod
from controlplane.db import migrate as migrate_mod
from controlplane.db.seed import seed_switches
from controlplane.orchestrator import loop as orch_loop
from controlplane.orchestrator import spawn


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(conn_mod, "DB_PATH", str(tmp_path / "orch.db"))
    conn_mod._local.con = None
    migrate_mod.migrate()
    seed_switches()
    con = conn_mod.get_conn()
    con.execute(
        "INSERT INTO targets (id, program_name, platform, asset_type, primary_host, in_scope_hosts)"
        " VALUES ('t1','Uji','independent','web','app.example.com','[\"*.example.com\"]')")
    con.commit()
    return con


def test_tick_claims_and_spawns(db, tmp_path):
    """Celah utama: target terklaim HARUS menghasilkan run (bukan menggantung)."""
    out = orch_loop.tick(dry_run=True)

    assert out["claimed"] == "t1"
    assert out["spawned"]["target_id"] == "t1"
    assert out["spawned"]["run_id"], "harus ada run yang tercatat"

    runs = db.execute("SELECT id, target_id, role FROM worker_runs").fetchall()
    assert len(runs) == 1
    assert runs[0]["target_id"] == "t1"
    assert db.execute("SELECT status FROM targets WHERE id='t1'").fetchone()["status"] == "active"


def test_tick_respects_pause(db):
    db.execute("UPDATE runtime_switches SET value='paused' WHERE key='scheduler_status'")
    db.commit()

    out = orch_loop.tick(dry_run=True)
    assert out["claimed"] is None
    assert out["spawned"] is None
    assert db.execute("SELECT COUNT(*) AS n FROM worker_runs").fetchone()["n"] == 0


def test_tick_respects_kill_switch(db):
    db.execute("UPDATE runtime_switches SET value='1' WHERE key='kill_switch_active'")
    db.commit()

    out = orch_loop.tick(dry_run=True)
    assert out["claimed"] is None
    assert db.execute("SELECT COUNT(*) AS n FROM worker_runs").fetchone()["n"] == 0


def test_tick_does_not_exceed_max_workers(db, monkeypatch):
    monkeypatch.setattr(orch_loop, "MAX_WORKERS", 1)
    # Heartbeat segar penting: run tanpa heartbeat memang SAH dianggap timeout
    # oleh liveness dan akan membebaskan slot (perilaku benar, bukan bug).
    db.execute(
        "INSERT INTO worker_runs (id, target_id, role, status, last_heartbeat_at)"
        " VALUES ('r0','t1','worker','running', CURRENT_TIMESTAMP)")
    db.commit()

    out = orch_loop.tick(dry_run=True)
    assert out["timeouts"] == [], "heartbeat segar tidak boleh dianggap timeout"
    assert out["claimed"] is None, "slot penuh: tidak boleh klaim"


def test_spawn_failure_returns_target_to_queue(db, monkeypatch):
    """Bila spawn gagal, target TIDAK boleh tertinggal `active` tanpa proses."""
    def boom(*a, **kw):
        raise OSError("exec gagal")

    monkeypatch.setattr(spawn, "spawn_worker", boom)
    out = orch_loop.tick(dry_run=True)

    assert out["claimed"] == "t1"
    assert "spawn_error" in out["spawned"]
    # Target harus keluar dari `active` (queued lagi atau quarantined bila
    # attempt sudah mentok) — yang penting bukan menggantung.
    status = db.execute("SELECT status, attempt_count FROM targets WHERE id='t1'").fetchone()
    assert status["status"] != "active", f"target menggantung di status {status['status']}"


def test_dry_run_leaves_no_running_process(db):
    """dry_run tidak boleh meninggalkan run `running` yang menahan slot."""
    orch_loop.tick(dry_run=True)
    n = db.execute("SELECT COUNT(*) AS n FROM worker_runs WHERE status='running'").fetchone()["n"]
    assert n == 0


def test_dry_run_never_calls_popen(db, monkeypatch):
    called = []

    class NoPopen:
        def __getattr__(self, name):
            return getattr(spawn.subprocess, name)

        def Popen(self, *a, **kw):  # noqa: N802 - meniru nama asli
            called.append(a)
            raise AssertionError("Popen tidak boleh dipanggil saat dry_run")

    monkeypatch.setattr(spawn, "subprocess", NoPopen())
    orch_loop.tick(dry_run=True)
    assert called == []


def test_spawn_records_provider_snapshot_null_when_unset(db):
    """Tanpa role_settings, snapshot NULL — bukan crash (F-25)."""
    out = orch_loop.tick(dry_run=True)
    run_id = out["spawned"]["run_id"]
    row = db.execute(
        "SELECT provider_id, model_id, agent_config FROM worker_runs WHERE id=?", (run_id,)
    ).fetchone()
    assert row["provider_id"] is None
    assert row["model_id"] is None
    assert row["agent_config"] is None
