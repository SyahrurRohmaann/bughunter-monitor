"""N34: run `succeeded` (exit 0) harus disapu breaker -> target `completed`.

Bug produksi: `agent.loop._close_run` menutup exit 0 sebagai
`worker_runs.status='succeeded'`, sedangkan `breaker.sweep_exits()` hanya
memindai `status='failed'`. Akibatnya target tertinggal `active` selamanya
setelah worker sukses (terlihat live: run `7cfd44be` succeeded, target tetap
active). Tes ini mengunci kontrak yang benar: exit 0 -> completed, tepat sekali.
"""

import pytest

import controlplane.db.conn as conn_mod
from controlplane.db import migrate as migrate_mod
from controlplane.db.seed import seed_switches
from controlplane.orchestrator import breaker


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(conn_mod, "DB_PATH", str(tmp_path / "n34.db"))
    conn_mod._local.con = None
    migrate_mod.migrate()
    seed_switches()
    con = conn_mod.get_conn()
    con.execute(
        "INSERT INTO targets (id, program_name, platform, asset_type, primary_host,"
        " in_scope_hosts, status) VALUES"
        " ('t1','N34','independent','web','example.com','[\"*.example.com\"]','active')")
    con.commit()
    return con


def _run(con, run_id, status, exit_code, end_reason):
    con.execute(
        "INSERT INTO worker_runs (id, target_id, role, status, exit_code, end_reason)"
        " VALUES (?,?,?,?,?,?)", (run_id, "t1", "worker", status, exit_code, end_reason))
    con.commit()


def test_sweep_exits_menyapu_run_succeeded_jadi_completed(db):
    _run(db, "r-ok", "succeeded", 0, "agent_exit_0")
    result = breaker.apply_exit("r-ok", "t1", 0)
    assert result["outcome"] == "completed"

    db.execute("UPDATE targets SET status='active' WHERE id='t1'")
    db.execute("UPDATE worker_runs SET status='succeeded', end_reason='agent_exit_0' WHERE id='r-ok'")
    db.commit()

    assert breaker.sweep_exits() == {"swept": 1}
    row = db.execute("SELECT status FROM targets WHERE id='t1'").fetchone()
    assert row["status"] == "completed"
    assert db.execute("SELECT status FROM worker_runs WHERE id='r-ok'").fetchone()["status"] == "succeeded"
    assert breaker.sweep_exits() == {"swept": 0}


def test_sweep_tidak_menghukum_run_running(db):
    _run(db, "r-run", "running", None, None)
    assert breaker.sweep_exits() == {"swept": 0}
    assert db.execute("SELECT status FROM targets WHERE id='t1'").fetchone()["status"] == "active"


def test_sweep_succeeded_orphaned_tidak_mematikan_target(db):
    """Run succeeded tapi ditandai orphaned (restart orchestrator) -> completed."""
    _run(db, "r-orph", "succeeded", 0, None)
    assert breaker.sweep_exits() == {"swept": 1}
    row = db.execute("SELECT status FROM targets WHERE id='t1'").fetchone()
    assert row["status"] == "completed"


@pytest.mark.parametrize("settled", ["quarantined", "completed", "blocked"])
def test_sweep_tidak_melempar_untuk_target_settled(db, settled):
    """Target settled tidak punya transisi legal -> sweep tidak boleh crash.

    Live: target `quarantined` + run `succeeded` lama membuat
    `quarantined -> completed` melempar TransitionError dan orchestrator
    crash-loop. Sweep harus menandai run tersapu tanpa apply_exit.
    """
    db.execute(
        "UPDATE targets SET status=?, quarantine_reason=CASE WHEN ?='quarantined'"
        " THEN 'breaker test' ELSE quarantine_reason END WHERE id='t1'", (settled, settled))
    db.commit()
    _run(db, "r-old", "succeeded", 0, None)
    assert breaker.sweep_exits() == {"swept": 1}
    assert db.execute("SELECT status FROM targets WHERE id='t1'").fetchone()["status"] == settled
    assert db.execute(
        "SELECT end_reason FROM worker_runs WHERE id='r-old'").fetchone()["end_reason"] == "swept"
    assert breaker.sweep_exits() == {"swept": 0}


@pytest.mark.parametrize("live_state", ["queued", "blocked", "completed"])
def test_sweep_exit_0_tidak_melempar_untuk_target_bukan_active(db, live_state):
    """Exit 0 saat target bukan `active` tidak boleh transisi ke `completed`.

    Live: orchestrator restart mengembalikan target ke `queued`, lalu run
    `succeeded` lama disapu -> `queued -> completed` melempar TransitionError
    dan orchestrator crash-loop (NRestarts=256).
    """
    db.execute(
        "UPDATE targets SET status=?, quarantine_reason='recovery' WHERE id='t1'",
        (live_state,))
    db.commit()
    _run(db, "r-succ", "succeeded", 0, None)
    assert breaker.sweep_exits() == {"swept": 1}
    assert db.execute("SELECT status FROM targets WHERE id='t1'").fetchone()["status"] == live_state
    assert db.execute(
        "SELECT status FROM worker_runs WHERE id='r-succ'").fetchone()["status"] == "succeeded"


def test_run_forever_lanjut_setelah_tick_gagal(monkeypatch):
    """Satu tick yang melempar tidak boleh menghentikan daemon (crash-loop live)."""
    from controlplane.orchestrator import loop as orch_loop

    calls = []

    def fake_tick(dry_run=False):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("tick gagal")
        raise KeyboardInterrupt

    monkeypatch.setattr(orch_loop, "tick", fake_tick)
    monkeypatch.setattr(orch_loop.time, "sleep", lambda *_: None)
    with pytest.raises(KeyboardInterrupt):
        orch_loop.run_forever()
    assert len(calls) == 2

