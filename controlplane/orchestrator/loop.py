"""Loop tick orchestrator (T4.1).

Tick tiap `CP_TICK_S` (default 5 dtk). Urutan per tick (ADD 7.1):
1. baca switches; 2. deteksi timeout/exit; 3. breaker; 4. klaim bila
scheduler active, drain 0, kill 0, slot < MAX_WORKERS.
"""

from __future__ import annotations

import os
import time

from controlplane.db.conn import get_conn
from controlplane.db.seed import get_switches
from controlplane.orchestrator import breaker, claim, liveness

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


def tick() -> dict:
    switches = get_switches()
    timeouts = liveness.check_timeouts()
    breaker_swept = breaker.sweep_exits()
    claimed = None
    if should_claim(switches):
        con = get_conn()
        if claim.running_worker_count(con) < MAX_WORKERS:
            row = claim.claim_next_target()
            claimed = row["id"] if row else None
    return {"switches": switches, "timeouts": timeouts, "breaker": breaker_swept, "claimed": claimed}


def run_forever() -> None:
    while True:
        tick()
        time.sleep(TICK_S)
