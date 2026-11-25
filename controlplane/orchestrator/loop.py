"""Loop tick orchestrator (T4.1 + N1: claim -> spawn).

Tick tiap `CP_TICK_S` (default 5 dtk). Urutan per tick (ADD 7.1):
1. baca switches; 2. deteksi timeout/exit; 3. breaker; 4. klaim bila
scheduler active, drain 0, kill 0, slot < MAX_WORKERS; 5. **spawn** worker
untuk target yang baru diklaim.

Sebelum perbaikan ini `tick()` hanya mengklaim lalu berhenti: target menjadi
`active` tanpa proses apa pun, sehingga menggantung selamanya. Itu celah nyata
yang tidak tertangkap tes M4 karena tes menguji `spawn_worker` terpisah dari
`tick()`.
"""

from __future__ import annotations

import os
import time

from controlplane.db.conn import get_conn
from controlplane.db.seed import get_switches
from controlplane.orchestrator import breaker, claim, liveness, spawn

MAX_WORKERS = int(os.environ.get("CP_MAX_WORKERS", "2"))
TICK_S = float(os.environ.get("CP_TICK_S", "5"))


def should_claim(switches: dict[str, str]) -> bool:
    if switches.get("kill_switch_active") == "1":
        return False
    if switches.get("scheduler_status") != "active":
        return False
    if switches.get("drain_mode") == "1":
        return False
    return True


def _spawn_for(target_id: str, dry_run: bool) -> dict | None:
    """Spawn satu worker. Kegagalan spawn menutup target kembali ke queued.

    ``spawn_worker`` menutup row run-nya sendiri saat Popen gagal; di sini kita
    memastikan target tidak tertinggal `active` tanpa proses (penyebab target
    menggantung). Return ringkasan spawn atau None.
    """
    try:
        result = spawn.spawn_worker(target_id, role="worker", dry_run=dry_run)
    except Exception as exc:  # noqa: BLE001 - satu target gagal tidak boleh menghentikan tick
        con = get_conn()
        row = con.execute("SELECT status FROM targets WHERE id = ?", (target_id,)).fetchone()
        if row is not None and row["status"] == "active":
            breaker.apply_exit(run_id="", target_id=target_id, exit_code=30)
        return {"target_id": target_id, "spawn_error": exc.__class__.__name__}
    return {"target_id": target_id, "run_id": result.get("run_id"),
            "pid": result.get("pid"), "pgid": result.get("pgid")}


def tick(dry_run: bool = False) -> dict:
    switches = get_switches()
    timeouts = liveness.check_timeouts()
    breaker_swept = breaker.sweep_exits()
    claimed = None
    spawned = None
    if should_claim(switches):
        con = get_conn()
        if claim.running_worker_count(con) < MAX_WORKERS:
            row = claim.claim_next_target()
            if row is not None:
                claimed = row["id"]
                spawned = _spawn_for(row["id"], dry_run)
    return {"switches": switches, "timeouts": timeouts, "breaker": breaker_swept,
            "claimed": claimed, "spawned": spawned}


def run_forever(dry_run: bool = False) -> None:
    while True:
        tick(dry_run=dry_run)
        time.sleep(TICK_S)
