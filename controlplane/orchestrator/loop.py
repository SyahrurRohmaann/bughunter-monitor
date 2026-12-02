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
from controlplane.orchestrator import breaker, claim, gate_timeout, liveness, spawn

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


def _has_draft_finding(con, target_id: str) -> bool:
    row = con.execute(
        "SELECT 1 FROM findings WHERE target_id = ? AND status = 'draft' LIMIT 1",
        (target_id,),
    ).fetchone()
    return row is not None


def _verifier_running(con, target_id: str) -> bool:
    row = con.execute(
        "SELECT 1 FROM worker_runs WHERE role = 'verifier' AND target_id = ?"
        " AND status = 'running' LIMIT 1",
        (target_id,),
    ).fetchone()
    return row is not None


def _spawn_verifier_for(target_id: str, switches: dict[str, str], dry_run: bool) -> dict | None:
    """Spawn verifier untuk target yang punya finding draft (N4.5).

    Dilewati diam-diam (return None) bila salah satu syarat tidak terpenuhi:
    kill switch aktif, drain mode, role_settings.verifier belum diset, tidak
    ada finding draft, atau sudah ada verifier `running` untuk target ini.
    Kegagalan spawn verifier TIDAK boleh menggagalkan worker yang sudah jalan;
    exception ditangkap dan dilaporkan di dict hasil tick.
    """
    if switches.get("kill_switch_active") == "1":
        return None
    if switches.get("drain_mode") == "1":
        return None
    try:
        snapshot = spawn.load_agent_snapshot("verifier")
    except Exception as exc:  # noqa: BLE001 - pengaturan belum siap bukan alasan mematikan tick
        return {"target_id": target_id, "verifier_spawn_error": exc.__class__.__name__}
    if snapshot["provider_id"] is None:
        return None

    con = get_conn()
    if not _has_draft_finding(con, target_id):
        return None
    if _verifier_running(con, target_id):
        return None

    try:
        result = spawn.spawn_worker(target_id, role="verifier", dry_run=dry_run)
    except Exception as exc:  # noqa: BLE001 - worker yang sudah jalan tidak boleh ikut gagal
        return {"target_id": target_id, "verifier_spawn_error": exc.__class__.__name__}
    return {"target_id": target_id, "run_id": result.get("run_id"),
            "pid": result.get("pid"), "pgid": result.get("pgid")}


def _write_orchestrator_heartbeat() -> None:
    """Tulis PID + timestamp proses ini ke runtime_switches (healthz A4).

    `healthz` tidak bisa membedakan "orchestrator hidup" dari "API hidup"
    tanpa ini: pid API salah dilaporkan sebagai pid orchestrator. Nilai
    datetime('now') SQLite menghindari drift jam antara dua proses.
    Satu tick gagal tidak boleh mematikan daemon — heartbeat dibungkus try.
    """
    try:
        con = get_conn()
        con.execute(
            "INSERT INTO runtime_switches (key, value, updated_at) VALUES (?, ?, datetime('now'))"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value,"
            " updated_at = excluded.updated_at",
            ("orchestrator_heartbeat", f"pid={os.getpid()}"),
        )
        con.commit()
    except Exception:  # noqa: BLE001 - heartbeat gagal bukan alasan mematikan tick
        import sys

        sys.stderr.write("[orchestrator] heartbeat gagal ditulis\n")


def tick(dry_run: bool = False) -> dict:
    _write_orchestrator_heartbeat()
    switches = get_switches()
    timeouts = liveness.check_timeouts()
    breaker_swept = breaker.sweep_exits()
    # Gate pending > timeout di-reject otomatis (T3.5/D-15) — tanpa ini target
    # dengan gate terabaikan menggantung `blocked` selamanya.
    gates_rejected = gate_timeout.auto_reject_stale_gates()
    claimed = None
    spawned = None
    verifier_spawned = None
    if should_claim(switches):
        con = get_conn()
        if claim.running_worker_count(con) < MAX_WORKERS:
            row = claim.claim_next_target()
            if row is not None:
                claimed = row["id"]
                spawned = _spawn_for(row["id"], dry_run)
                if spawned and "run_id" in spawned:
                    verifier_spawned = _spawn_verifier_for(row["id"], switches, dry_run)
    return {"switches": switches, "timeouts": timeouts, "breaker": breaker_swept,
            "gates_rejected": gates_rejected,
            "claimed": claimed, "spawned": spawned, "verifier_spawned": verifier_spawned}


def run_forever(dry_run: bool = False) -> None:
    """Loop abadi: satu tick gagal TIDAK boleh mematikan daemon.

    Produksi: satu `TransitionError` di dalam `sweep_exits` membuat systemd
    me-restart terus-menerus (NRestarts ratusan), sehingga tidak ada tick yang
    selesai dan tidak ada target yang diklaim. Tick yang melempar dicatat ke
    stderr lalu loop lanjut; breaker/liveness tetap jalan di tick berikutnya.
    """
    while True:
        try:
            tick(dry_run=dry_run)
        except Exception as exc:  # noqa: BLE001 - daemon harus tetap hidup
            import sys
            sys.stderr.write(f"[orchestrator] tick gagal: {exc!r}\n")
        time.sleep(TICK_S)
