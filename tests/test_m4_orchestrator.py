"""Tes orchestrator M4: T4.1 loop, T4.2 klaim atomik, T4.4 liveness, T4.6 breaker.

DoD (06-implementation-plan.md):
- T4.1: tick baca switch; pause/drain/kill berhenti klaim.
- T4.2: race N thread — tiap target diklaim tepat sekali.
- T4.4: tanpa heartbeat > CP_HEARTBEAT_TIMEOUT_S → run timeout + killpg.
- T4.6: exit 10 tanpa penalti attempt; attempt>=max → quarantined + event
  circuit_breaker_tripped.

Fixture tiap tes: DB SQLite fresh di tmp_path (pola test_m2_auth_api.py).
"""

from __future__ import annotations

import threading

import pytest

import controlplane.db.conn as conn_mod
from controlplane.db import migrate as migrate_mod
from controlplane.db.seed import seed_switches
from controlplane.orchestrator import breaker, claim, liveness, loop


@pytest.fixture()
def db(tmp_path, monkeypatch):
    """DB fresh + seed switch default; kembalikan helper bikin target+run."""
    conn_mod.DB_PATH = str(tmp_path / "control_m4.db")
    conn_mod._local.con = None
    migrate_mod.migrate()
    seed_switches()

    def add_target(tid="t1", status="queued", attempt_count=0, max_attempts=3,
                   last_attempt_at=None, created_at=None):
        con = conn_mod.get_conn()
        con.execute(
            "INSERT INTO targets (id, program_name, platform, asset_type, primary_host,"
            " in_scope_hosts, status, attempt_count, max_attempts, last_attempt_at, created_at)"
            " VALUES (?, ?, 'vdp', 'web', 'h.example', '[]', ?, ?, ?, ?, ?)",
            (tid, "Program", status, attempt_count, max_attempts,
             last_attempt_at, created_at or "2026-01-01 00:00:00"),
        )
        con.commit()
        return con.execute("SELECT * FROM targets WHERE id = ?", (tid,)).fetchone()

    def add_area(target_id="t1", area_id=None, status="pending", verdict=None):
        con = conn_mod.get_conn()
        con.execute(
            "INSERT INTO target_areas (id, target_id, scope, bug_classes, status, verdict)"
            " VALUES (?, ?, '*.example.com', '[]', ?, ?)",
            (area_id or f"{target_id}:a1", target_id, status, verdict),
        )
        con.commit()

    def add_run(run_id="r1", target_id="t1", status="running", pid=None, pgid=None,
                exit_code=None, end_reason=None, last_heartbeat_at=None, role="worker"):
        con = conn_mod.get_conn()
        con.execute(
            "INSERT INTO worker_runs (id, target_id, role, pid, pgid, status, exit_code,"
            " last_heartbeat_at, end_reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (run_id, target_id, role, pid, pgid, status, exit_code, last_heartbeat_at,
             end_reason),
        )
        con.commit()
        return con.execute("SELECT * FROM worker_runs WHERE id = ?", (run_id,)).fetchone()

    return {"target": add_target, "area": add_area, "run": add_run,
            "con": conn_mod.get_conn()}


def _events(con, event_type=None):
    sql = "SELECT * FROM pipeline_events"
    params: tuple = ()
    if event_type:
        sql += " WHERE event_type = ?"
        params = (event_type,)
    return con.execute(sql + " ORDER BY id", params).fetchall()


def _set_switch(key, value):
    conn_mod.get_conn().execute("UPDATE runtime_switches SET value = ? WHERE key = ?", (value, key))
    conn_mod.get_conn().commit()


# --- T4.1: loop tick ---------------------------------------------------------

def test_tick_mengklaim_target_aktif(db):
    db["target"](status="queued")
    result = loop.tick()
    assert result["claimed"] == "t1"
    row = db["con"].execute("SELECT status, attempt_count FROM targets WHERE id='t1'").fetchone()
    assert row["status"] == "active"
    assert row["attempt_count"] == 0  # attempt dihitung saat siklus selesai (breaker), bukan saat klaim
    assert _events(db["con"], "task.started")  # event claim tertulis


@pytest.mark.parametrize("switches", [
    {"scheduler_status": "paused"},
    {"drain_mode": "1"},
    {"kill_switch_active": "1"},
])
def test_tick_tidak_klaim_saik_switch(db, switches):
    db["target"](status="queued")
    for key, value in switches.items():
        _set_switch(key, value)
    assert loop.tick()["claimed"] is None
    row = db["con"].execute("SELECT status FROM targets WHERE id='t1'").fetchone()
    assert row["status"] == "queued"


def test_tick_kosong_tidak_claim(db):
    assert loop.tick()["claimed"] is None


def test_tick_slot_penuh_tidak_klaim(db, monkeypatch):
    db["target"](status="queued")
    monkeypatch.setattr(loop, "MAX_WORKERS", 1)
    db["target"]("t-lain", status="active")  # FK worker_runs.target_id
    # heartbeat masa depan: check_timeouts di tick tidak boleh membunuh run ini
    # (tick urutan: timeout sweep -> breaker -> klaim, ADD 7.1).
    db["run"](run_id="r-busy", target_id="t-lain", status="running",
              last_heartbeat_at="9999-12-31 23:59:59")
    assert loop.tick()["claimed"] is None
    row = db["con"].execute("SELECT status FROM targets WHERE id='t1'").fetchone()
    assert row["status"] == "queued"


def test_should_claim_matrix(db):
    assert loop.should_claim({"scheduler_status": "active", "kill_switch_active": "0",
                              "drain_mode": "0"}) is True
    assert loop.should_claim({"scheduler_status": "paused", "kill_switch_active": "0",
                              "drain_mode": "0"}) is False
    assert loop.should_claim({"scheduler_status": "active", "kill_switch_active": "1",
                              "drain_mode": "0"}) is False
    assert loop.should_claim({"scheduler_status": "active", "kill_switch_active": "0",
                              "drain_mode": "1"}) is False


# --- T4.2: klaim atomik (race N thread) --------------------------------------

def test_claim_race_setiap_target_tepat_satu_kali(db):
    """10 target, 10 thread: tiap target diklaim tepat sekali, tidak ada duplikat."""
    ids = [f"t-{i:02d}" for i in range(10)]
    for tid in ids:
        db["target"](tid=tid, status="queued")

    results: list[str | None] = []
    lock = threading.Lock()

    def worker():
        row = claim.claim_next_target()
        with lock:
            results.append(row["id"] if row else None)

    threads = [threading.Thread(target=worker) for _ in ids]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    claimed = sorted(r for r in results if r is not None)
    assert claimed == sorted(ids)                       # tiap target tepat sekali
    assert len(claimed) == len(set(claimed))            # tanpa duplikat
    statuses = {r[0] for r in db["con"].execute("SELECT status FROM targets")}
    assert statuses == {"active"}


def test_claim_antistarvation_fifo(db):
    """last_attempt_at terlama lebih dulu; bila sama, created_at terlama (ORDER BY contract)."""
    db["target"]("t-pertama", status="queued", created_at="2025-01-01 00:00:00")
    db["target"]("t-kedua", status="queued", created_at="2025-06-01 00:00:00")
    row = claim.claim_next_target()
    assert row["id"] == "t-pertama"  # last_attempt_at sama-sama NULL -> created_at ASC

    db["target"]("t-pernah", status="queued", last_attempt_at="2026-01-01 00:00:00",
                 created_at="2024-01-01 00:00:00")
    db["target"]("t-baru", status="queued", created_at="2024-01-01 00:00:00")
    row = claim.claim_next_target()
    assert row["id"] == "t-baru"  # NULL last_attempt_at mengalahkan yang pernah attempt


def test_claim_kosong_kembalikan_none(db):
    assert claim.claim_next_target() is None


# --- T4.4: heartbeat + timeout ------------------------------------------------

def test_timeout_run_tanpa_heartbeat(db):
    db["target"](status="active")
    db["run"](run_id="r-stale", pgid=None, last_heartbeat_at="2026-01-01 00:00:00")  # pgid NULL di Windows dev
    timed_out = liveness.check_timeouts(timeout_s=60)
    assert timed_out == ["r-stale"]
    row = db["con"].execute("SELECT status, end_reason FROM worker_runs WHERE id='r-stale'").fetchone()
    assert row["status"] == "timeout"
    assert "no heartbeat" in row["end_reason"]
    ev = _events(db["con"], "worker.timeout")
    assert len(ev) == 1 and ev[0]["severity"] == "error"


def test_heartbeat_baru_tidak_timeout(db):
    db["target"](status="active")
    db["con"].execute("INSERT INTO worker_runs (id, target_id, role, status, last_heartbeat_at)"
                      " VALUES ('r-fresh', 't1', 'worker', 'running', datetime('now'))")
    db["con"].commit()
    assert liveness.check_timeouts(timeout_s=60) == []
    row = db["con"].execute("SELECT status FROM worker_runs WHERE id='r-fresh'").fetchone()
    assert row["status"] == "running"


def test_timeout_di_bawah_batas_tidak_kena(db):
    db["target"](status="active")
    # heartbeat 30 detik lalu, batas 60 detik -> aman
    db["con"].execute("INSERT INTO worker_runs (id, target_id, role, pgid, status, last_heartbeat_at)"
                      " VALUES ('r-hb', 't1', 'worker', NULL, 'running', datetime('now', '-30 seconds'))")
    db["con"].commit()
    assert liveness.check_timeouts(timeout_s=60) == []


def test_timeout_env_default(db, monkeypatch):
    monkeypatch.setenv("CP_HEARTBEAT_TIMEOUT_S", "42")
    assert liveness.heartbeat_timeout_seconds() == 42
    monkeypatch.setenv("CP_HEARTBEAT_TIMEOUT_S", "bukan-angka")
    assert liveness.heartbeat_timeout_seconds() == liveness.DEFAULT_TIMEOUT_S
    monkeypatch.delenv("CP_HEARTBEAT_TIMEOUT_S", raising=False)
    assert liveness.heartbeat_timeout_seconds() == liveness.DEFAULT_TIMEOUT_S


# --- T4.6: breaker + exit code mapping ----------------------------------------

def test_exit_0_semua_area_closed(db):
    db["target"](status="active")
    db["run"](run_id="r1")
    db["area"](status="closed", verdict="not-vulnerable")
    result = breaker.apply_exit("r1", "t1", 0)
    assert result["outcome"] == "completed"
    assert db["con"].execute("SELECT status FROM targets WHERE id='t1'").fetchone()["status"] == "completed"
    run = db["con"].execute("SELECT status, end_reason FROM worker_runs WHERE id='r1'").fetchone()
    assert run["status"] == "succeeded"


def test_exit_0_area_belum_closed_tetap_completed(db):
    """Exit 0 = worker selesai mandiri; area `probed` tak wajib jadi `closed`.

    Audit "tidak ada temuan" tetap valid. Mengulang run hanya membakar biaya
    lalu berakhir blocked/quarantined, jadi exit 0 -> completed.
    """
    db["target"](status="active")
    db["run"](run_id="r1")
    db["area"](status="probed")
    result = breaker.apply_exit("r1", "t1", 0)
    assert result["outcome"] == "completed"
    assert db["con"].execute(
        "SELECT status FROM targets WHERE id='t1'").fetchone()["status"] == "completed"
    run = db["con"].execute("SELECT status FROM worker_runs WHERE id='r1'").fetchone()
    assert run["status"] == "succeeded"


def test_exit_0_tanpa_area_tetap_completed(db):
    db["target"](status="active")
    db["run"](run_id="r1")
    assert breaker.apply_exit("r1", "t1", 0)["outcome"] == "completed"


def test_exit_10_gate_tanpa_penalti(db):
    db["target"](status="active")
    db["run"](run_id="r1")
    result = breaker.apply_exit("r1", "t1", 10)
    assert result["outcome"] == "gate"
    assert result["attempt_count"] == 0  # tanpa penalti attempt (D-02)
    row = db["con"].execute("SELECT status FROM targets WHERE id='t1'").fetchone()
    assert row["status"] == "blocked"
    run = db["con"].execute("SELECT status, end_reason FROM worker_runs WHERE id='r1'").fetchone()
    assert run["status"] == "failed" and run["end_reason"] == "exit_10_gate"
    # attempt_count di target tetap 0
    assert db["con"].execute("SELECT attempt_count FROM targets WHERE id='t1'").fetchone()["attempt_count"] == 0


def test_exit_20_scope_violation_event(db):
    db["target"](status="active")
    db["run"](run_id="r1")
    db["area"](status="closed", verdict="x")
    breaker.apply_exit("r1", "t1", 20)
    evs = _events(db["con"], "scope.violation")
    assert len(evs) == 1 and evs[0]["severity"] == "error"
    assert evs[0]["target_id"] == "t1" and evs[0]["run_id"] == "r1"


def test_exit_gagal_under_max_requeue(db):
    db["target"](status="active", attempt_count=0, max_attempts=3)
    db["run"](run_id="r1")
    result = breaker.apply_exit("r1", "t1", 30)  # transient
    assert result["outcome"] == "queued"
    assert result["attempt_count"] == 1
    row = db["con"].execute("SELECT status, attempt_count FROM targets WHERE id='t1'").fetchone()
    assert row["status"] == "queued" and row["attempt_count"] == 1
    run = db["con"].execute("SELECT status FROM worker_runs WHERE id='r1'").fetchone()
    assert run["status"] == "failed"


def test_attempt_max_quarantine_plus_event(db):
    db["target"](status="active", attempt_count=1, max_attempts=2)
    db["run"](run_id="r1")
    result = breaker.apply_exit("r1", "t1", 1)  # crash; attempt jadi 2/2
    assert result["outcome"] == "quarantined"
    row = db["con"].execute("SELECT status, quarantine_reason, attempt_count FROM targets WHERE id='t1'").fetchone()
    assert row["status"] == "quarantined"
    assert row["quarantine_reason"] and "breaker" in row["quarantine_reason"]
    assert row["attempt_count"] == 2
    evs = _events(db["con"], "circuit_breaker_tripped")
    assert len(evs) == 1 and evs[0]["severity"] == "critical"


@pytest.mark.parametrize("code", [None, 1, 137, -9])
def test_exit_crash_mapping(db, code):
    """Exit ≠ 0/10/20/30 = crash → siklus gagal (PRD ADD 6.1: kecuali 10)."""
    db["target"](status="active")
    db["run"](run_id="r1")
    assert breaker.map_exit_code(code) == "crash"
    assert breaker.apply_exit("r1", "t1", code)["outcome"] == "queued"


def test_map_exit_code_lengkap(db):
    assert breaker.map_exit_code(0) == "completed"
    assert breaker.map_exit_code(10) == "gate"
    assert breaker.map_exit_code(20) == "scope_violation"
    assert breaker.map_exit_code(30) == "transient"
    assert breaker.map_exit_code(1) == "crash"


def test_sweep_exits_idempoten(db):
    """Run failed disapu tepat sekali; sweep kedua tidak menghukum ulang."""
    db["target"](status="active", attempt_count=0, max_attempts=3)
    db["run"](run_id="r-sweep", exit_code=1, status="failed", end_reason=None)
    assert breaker.sweep_exits() == {"swept": 1}
    row = db["con"].execute("SELECT status, attempt_count FROM targets WHERE id='t1'").fetchone()
    assert row["status"] == "queued" and row["attempt_count"] == 1
    assert db["con"].execute(
        "SELECT end_reason FROM worker_runs WHERE id='r-sweep'").fetchone()["end_reason"] == "swept"
    # sweep kedua: tidak ada yang berubah
    assert breaker.sweep_exits() == {"swept": 0}
    row2 = db["con"].execute("SELECT attempt_count FROM targets WHERE id='t1'").fetchone()
    assert row2["attempt_count"] == 1  # attempt tidak naik lagi


def test_sweep_lewati_run_sudah_disapu(db):
    db["target"](status="active", max_attempts=2)
    db["run"](run_id="r-lama", exit_code=1, status="failed", end_reason="swept")
    db["run"](run_id="r-baru", exit_code=1, status="failed", end_reason=None)
    assert breaker.sweep_exits() == {"swept": 1}


# --- Integrasi kecil: tick + breaker ------------------------------------------

def test_tick_menyapu_run_failed(db):
    db["target"](status="active", attempt_count=0, max_attempts=3)
    db["run"](run_id="r9", exit_code=1, status="failed", end_reason=None)
    _set_switch("scheduler_status", "paused")  # jangan klaim baru
    result = loop.tick()
    assert result["claimed"] is None
    row = db["con"].execute("SELECT status, attempt_count FROM targets WHERE id='t1'").fetchone()
    assert row["status"] == "queued" and row["attempt_count"] == 1


def test_exit_20_scope_violation_pindah_blocked_tanpa_penalti(db):
    """Exit 20 bukan kegagalan sementara: target -> blocked, attempt tetap 0.

    Mengulang model yang sama akan mengulang host out-of-scope sampai attempt
    habis; `blocked` memberi operator kesempatan memperluas in_scope_hosts.
    """
    db["target"](status="active")
    db["run"](run_id="r1")
    result = breaker.apply_exit("r1", "t1", 20)
    assert result["outcome"] == "scope_blocked"
    assert result["attempt_count"] == 0
    row = db["con"].execute("SELECT status, attempt_count FROM targets WHERE id='t1'").fetchone()
    assert row["status"] == "blocked"
    assert row["attempt_count"] == 0
    run = db["con"].execute("SELECT status, end_reason FROM worker_runs WHERE id='r1'").fetchone()
    assert run["status"] == "failed"
    assert run["end_reason"] == "exit_20_scope_violation"
    evs = _events(db["con"], "scope.violation")
    assert len(evs) == 1 and evs[0]["severity"] == "error"


def test_exit_20_dari_status_bukan_active_jatuh_ke_jalur_gagal(db):
    """Bila target bukan `active`, transisi ke `blocked` tak sah -> retry biasa.

    Target `queued` + attempt 1/3: jalur gagal biasa menaikkan attempt dan
    tetap `queued` (bukan `blocked`).
    """
    db["target"](status="queued", attempt_count=1, max_attempts=3)
    db["run"](run_id="r1", status="failed")
    result = breaker.apply_exit("r1", "t1", 20)
    assert result["outcome"] == "queued"
    assert result["attempt_count"] == 2
    row = db["con"].execute(
        "SELECT status, attempt_count FROM targets WHERE id='t1'").fetchone()
    assert row["status"] == "queued" and row["attempt_count"] == 2
