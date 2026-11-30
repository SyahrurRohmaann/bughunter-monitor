"""Breaker + exit code mapping (T4.6, ADD 7.2 + D-02).

| Code | Arti                          | Dampak                          |
| ---- | ----------------------------- | ------------------------------- |
| 0    | Selesai normal                | completed bila semua area closed |
| 10   | Gate dibuat                   | blocked, TANPA penalti attempt   |
| 20   | Pelanggaran scope             | gagal + event scope.violation    |
| 30   | Gagal sementara (gateway)     | gagal                            |
| lain | Crash                         | gagal                            |

`attempt >= max_attempts` → quarantined + event circuit_breaker_tripped.
"""

from __future__ import annotations

import sqlite3

from controlplane.db.conn import get_conn, now_utc
from controlplane.db.queries import insert_event
from controlplane.db.transitions import transition_target

GATE_EXIT = 10
SCOPE_EXIT = 20
TRANSIENT_EXIT = 30


def map_exit_code(exit_code: int | None) -> str:
    if exit_code == 0:
        return "completed"
    if exit_code == GATE_EXIT:
        return "gate"
    if exit_code == SCOPE_EXIT:
        return "scope_violation"
    if exit_code == TRANSIENT_EXIT:
        return "transient"
    return "crash"


def apply_exit(run_id: str, target_id: str, exit_code: int | None) -> dict:
    """Terapkan exit code ke target. Return {outcome, attempt_count, max_attempts}.

    exit 0 -> completed. exit 0 berarti worker memanggil `finish` (selesai mandiri)
    atau model berhenti tanpa tool call: pekerjaan untuk siklus ini TUNTAS dari sisi
    agent. Target tidak diwajibkan punya area bertanda `closed` (audit "tidak ada
    temuan" tetap valid) — mengulang run hanya membakar biaya lalu berakhir
    quarantine/blocked. Run ditutup `succeeded`; selain exit 0 `failed`.
    """
    con = get_conn()
    row = con.execute("SELECT * FROM targets WHERE id = ?", (target_id,)).fetchone()
    outcome = map_exit_code(exit_code)

    if outcome == "gate":
        # Exit 10: target blocked, tanpa penalti attempt (D-02).
        transition_target(con, row_id=target_id, from_status=row["status"], to_status="blocked",
                          actor="orchestrator", trigger="exit_10_gate")
        con.execute("UPDATE worker_runs SET status='failed', ended_at=?, end_reason='exit_10_gate'"
                    " WHERE id=?", (now_utc(), run_id))
        con.commit()
        return {"outcome": "gate", "attempt_count": row["attempt_count"], "max_attempts": row["max_attempts"]}

    if outcome == "scope_violation":
        insert_event(con, agent_id="orchestrator", event_type="scope.violation", severity="error",
                     payload={"run_id": run_id, "target_id": target_id, "exit_code": exit_code},
                     target_id=target_id, run_id=run_id)
        # Exit 20 = model mencoba host di luar scope. Ini bukan kegagalan
        # sementara: mengulang dengan model yang sama akan mengulang kesalahan
        # yang sama sampai attempt habis dan target terkunci. Pindahkan ke
        # `blocked` (tanpa penalti attempt) agar operator memperluas scope di
        # `in_scope_hosts` lalu menyetujui gate. Prasyarat `blocked` harus
        # target `active`; bila bukan, jatuh ke jalur gagal biasa di bawah.
        if row["status"] == "active":
            transition_target(con, row_id=target_id, from_status="active",
                              to_status="blocked", actor="orchestrator",
                              trigger="exit_20_scope_violation",
                              payload={"run_id": run_id, "exit_code": exit_code})
            con.execute("UPDATE worker_runs SET status='failed', ended_at=?,"
                        " end_reason='exit_20_scope_violation' WHERE id=?",
                        (now_utc(), run_id))
            con.commit()
            return {"outcome": "scope_blocked", "attempt_count": row["attempt_count"],
                    "max_attempts": row["max_attempts"]}

    completed = outcome == "completed"

    # Siklus gagal: attempt+1, last_attempt_at diperbarui (anti-starvation).
    attempt = row["attempt_count"] + 1
    if completed:
        # `completed` hanya legal dari `active` (db/state.py). Bila run exit 0
        # disapu saat target sudah tidak `active` (mis. orchestrator restart
        # membuat target kembali `queued`), paksa transisi akan melempar
        # TransitionError dan mematikan proses. Kasus ini tidak butuh transisi
        # target (run memang sukses); cukup tutup run.
        if row["status"] == "active":
            transition_target(con, row_id=target_id, from_status="active", to_status="completed",
                              actor="orchestrator", trigger="exit_0",
                              payload={"attempt_count": row["attempt_count"], "exit_code": exit_code,
                                       "areas_closed": _all_areas_closed(con, target_id)})
        con.execute("UPDATE worker_runs SET status='succeeded', ended_at=? WHERE id=?", (now_utc(), run_id))
        con.commit()
        return {"outcome": "completed", "attempt_count": row["attempt_count"],
                "max_attempts": row["max_attempts"]}

    if attempt >= row["max_attempts"]:
        reason = f"breaker: attempt {attempt}/{row['max_attempts']} (run {run_id})"
        transition_target(con, row_id=target_id, from_status=row["status"], to_status="quarantined",
                          actor="orchestrator", trigger="breaker",
                          payload={"attempt_count": attempt, "max_attempts": row["max_attempts"]},
                          extra_sets="quarantine_reason = ?, quarantined_at = ?",
                          extra_params=(reason, now_utc()))
        insert_event(con, agent_id="orchestrator", event_type="circuit_breaker_tripped", severity="critical",
                     payload={"target_id": target_id, "attempt_count": attempt, "run_id": run_id},
                     target_id=target_id, run_id=run_id)
        con.execute("UPDATE targets SET attempt_count=? WHERE id=?", (attempt, target_id))
        con.execute("UPDATE worker_runs SET status='failed', ended_at=? WHERE id=?", (now_utc(), run_id))
        con.commit()
        return {"outcome": "quarantined", "attempt_count": attempt, "max_attempts": row["max_attempts"]}

    # Transisi `queued -> queued` ilegal. Target yang belum diklaim (status
    # masih `queued`) cukup catat attempt + cooldown; target `active` baru
    # melalui transisi cycle_failed.
    if row["status"] == "queued":
        insert_event(con, agent_id="orchestrator", event_type="target.status_changed",
                     severity="warn",
                     payload={"entity": "targets", "from": "queued", "to": "queued",
                              "trigger": "cycle_failed", "attempt_count": attempt,
                              "exit_code": exit_code},
                     target_id=target_id, run_id=run_id)
    else:
        transition_target(con, row_id=target_id, from_status=row["status"], to_status="queued",
                          actor="orchestrator", trigger="cycle_failed",
                          payload={"attempt_count": attempt, "exit_code": exit_code})
    con.execute("UPDATE targets SET attempt_count=?, last_attempt_at=CURRENT_TIMESTAMP WHERE id=?",
                (attempt, target_id))
    con.execute("UPDATE worker_runs SET status='failed', ended_at=? WHERE id=?", (now_utc(), run_id))
    con.commit()
    return {"outcome": "queued", "attempt_count": attempt, "max_attempts": row["max_attempts"]}


def _all_areas_closed(con: sqlite3.Connection, target_id: str) -> bool:
    """Exit 0 jadi `completed` hanya bila >= 1 area dan semuanya closed (02-technical-design §4)."""
    row = con.execute(
        "SELECT COUNT(*) AS total, SUM(CASE WHEN status='closed' THEN 1 ELSE 0 END) AS closed"
        " FROM target_areas WHERE target_id = ?", (target_id,)).fetchone()
    total = int(row["total"] or 0)
    return total > 0 and int(row["closed"] or 0) == total


def sweep_exits() -> dict:
    """Terapkan exit code ke target untuk setiap run yang sudah berakhir.

    `agent.loop._close_run` menutup run exit 0 sebagai `succeeded` (bukan
    `failed`), jadi penyapu WAJIB memindai `succeeded` juga — kalau tidak, target
    tertinggal `active` selamanya setelah worker sukses. `end_reason='swept'`
    membuat tiap run tepat sekali kena breaker (idempoten per tick); run
    `running` tidak pernah disentuh (liveness yang menanganinya).
    """
    con = get_conn()
    rows = con.execute(
        "SELECT id, target_id, exit_code FROM worker_runs"
        " WHERE status IN ('failed','succeeded')"
        " AND (end_reason IS NULL OR end_reason <> 'swept')").fetchall()
    settled = {"completed", "quarantined", "blocked"}
    for row in rows:
        target = con.execute(
            "SELECT status FROM targets WHERE id = ?", (row["target_id"],)).fetchone()
        # Target yang sudah settled (completed/ quarantined/ blocked) tidak
        # punya transisi legal keluar; memanggil apply_exit di sini melempar
        # TransitionError dan mematikan proses orchestrator (crash loop yang
        # benar-benar terjadi di produksi). Cukup tandai run tersapu (idempoten);
        # outcome sudah dicatat operator/breaker sebelumnya.
        if target is not None and target["status"] in settled:
            con.execute("UPDATE worker_runs SET end_reason='swept' WHERE id=?", (row["id"],))
            continue
        apply_exit(row["id"], row["target_id"], row["exit_code"])
        con.execute("UPDATE worker_runs SET end_reason='swept' WHERE id=?", (row["id"],))
    con.commit()
    return {"swept": len(rows)}
