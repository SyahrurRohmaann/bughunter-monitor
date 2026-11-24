"""Recovery startup (T4.7, ADD 7.6, 02-technical-design §3.5).

Saat orchestrator mulai:
1. Setiap ``worker_runs`` berstatus ``running`` diperiksa: bila process group
   masih hidup -> killpg + ``orphaned``; bila sudah mati -> juga ditutup
   ``orphaned`` (proses hilang tanpa exit code tercatat). Tanpa langkah kedua,
   run hantu tetap ``running`` selamanya dan menahan slot ``MAX_WORKERS``.
2. Target ``active`` tanpa run hidup -> dihitung sebagai siklus gagal
   (aturan 6.1: active -> queued dengan attempt+1).
3. Tepat SATU event ``orchestrator.recovered`` dengan jumlah yang dipulihkan.

Semua perubahan status targets lewat state machine terpusat (aturan keras
#3). ``worker_runs.status`` bukan entitas state machine target; ditulis
langsung di sini (konsisten dengan liveness.py/breaker.py yang sudah ada).
"""

from __future__ import annotations

import sqlite3

from controlplane.db.conn import get_conn, now_utc
from controlplane.db.queries import insert_event
from controlplane.db.state import check_target
from controlplane.db.transitions import transition_target
from controlplane.orchestrator import kill as kill_mod


def recover() -> dict:
    """Pulihkan keadaan setelah crash. Return ringkasan.

    Idempoten-ish: memanggil dua kali pada DB yang sudah pulih tidak
    memulihkan apa pun (tidak ada run ``running``, target ``active`` kosong),
    tetapi tetap menulis satu event ``orchestrator.recovered`` per start
    orchestrator (ADD 7.6 mewajibkan event startup).
    """
    con = get_conn()
    orphaned: list[str] = []

    rows = con.execute(
        "SELECT id, target_id, pgid FROM worker_runs WHERE status='running'").fetchall()
    for row in rows:
        alive = kill_mod.group_alive(row["pgid"])
        if alive:
            kill_mod.kill_process_group(row["pgid"])
        con.execute(
            "UPDATE worker_runs SET status='orphaned', ended_at=?, end_reason=? WHERE id=?",
            (now_utc(),
             "orchestrator_restart: group killed" if alive else "orchestrator_restart: process not alive",
             row["id"]),
        )
        orphaned.append(row["id"])
    con.commit()

    failed = _fail_orphaned_targets(con)

    insert_event(con, agent_id="orchestrator", event_type="orchestrator.recovered",
                 severity="warn",
                 payload={"orphaned_runs": orphaned, "orphaned_count": len(orphaned),
                          "failed_cycles": failed, "recovered": len(orphaned) + failed})
    con.commit()
    return {"orphaned": orphaned, "failed_cycles": failed,
            "recovered": len(orphaned) + failed}


def _fail_orphaned_targets(con: sqlite3.Connection) -> int:
    """Target active tanpa run hidup = siklus gagal (aturan 6.1, tanpa penalti ganda)."""
    active = con.execute("SELECT id FROM targets WHERE status='active'").fetchall()
    live_targets = {
        r["target_id"] for r in con.execute(
            "SELECT DISTINCT target_id FROM worker_runs WHERE status='running'")
    }
    failed = 0
    for row in active:
        if row["id"] in live_targets:
            continue
        check_target("active", "queued")  # lempar IllegalTransition bila tabel berubah
        transition_target(con, row_id=row["id"], from_status="active", to_status="queued",
                          actor="orchestrator", trigger="recovery_orphaned",
                          payload={"reason": "active tanpa run hidup setelah restart"})
        con.execute("UPDATE targets SET attempt_count = attempt_count + 1,"
                    " last_attempt_at=CURRENT_TIMESTAMP WHERE id=?", (row["id"],))
        con.commit()
        failed += 1
    return failed
