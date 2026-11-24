"""Kill process group (T4.5, ADD 7.4, D-01).

``kill_process_group(pgid)``: SIGTERM -> grace 5 dtk (``CP_KILL_GRACE_S``)
-> SIGKILL -> reap leader bila ada. Di non-POSIX (Windows dev) ``os.killpg``
tidak ada; fungsi tetap balik dengan aman dan menyatakan degradasi di
return value (tanpa crash). Produksi = Linux (A-05).

Aturan keras #2: pematian HANYA lewat ``os.killpg(pgid, ...)``. Tidak ada
``pkill -f`` / ``killall`` / pembunuhan per nama proses.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time

DEFAULT_GRACE_S = 5.0
_POLL_S = 0.1


def kill_grace_seconds() -> float:
    raw = os.environ.get("CP_KILL_GRACE_S", str(DEFAULT_GRACE_S))
    try:
        return float(raw)
    except ValueError:
        return DEFAULT_GRACE_S


def has_killpg() -> bool:
    """True bila platform mendukung os.killpg (POSIX)."""
    return hasattr(os, "killpg")


def group_alive(pgid: int | None) -> bool:
    """True bila process group masih ada. pgid tidak valid -> False.

    ``pgid <= 0`` sengaja dianggap mati: ``os.killpg(0, sig)`` berarti "grup
    milik pemanggil sendiri" dan nilai negatif berarti grup lain — keduanya
    bukan sasaran kill ini (aturan keras #2: hanya grup milik run).
    """
    if not pgid or pgid <= 0 or not has_killpg():
        return False
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # grup ada, tapi bukan milik kita


def kill_process_group(pgid: int | None, proc=None, grace_s: float | None = None) -> dict:
    """Matikan process group. Return ringkasan; tidak pernah raise untuk proses sudah mati.

    Return selalu berisi ``ok`` (bool) dan ``degraded`` (bool, True bila
    platform tidak mendukung killpg — Windows dev).
    """
    if pgid is None:
        return {"ok": True, "degraded": False, "signals": [], "reason": "no-pgid"}
    if pgid <= 0:
        # pgid 0 / negatif bukan sasaran yang sah (akan mengenai grup lain).
        return {"ok": False, "degraded": False, "signals": [], "reason": "invalid-pgid"}

    grace = kill_grace_seconds() if grace_s is None else grace_s
    if not has_killpg():
        # Windows dev: os.killpg tidak ada -> degradasi aman, jangan crash.
        reaped = _terminate_fallback(proc)
        return {"ok": True, "degraded": True, "signals": [],
                "reaped": reaped,
                "reason": "os.killpg unavailable (non-POSIX dev platform)"}

    signals: list[str] = []
    try:
        os.killpg(pgid, signal.SIGTERM)
        signals.append("SIGTERM")
    except ProcessLookupError:
        _reap(proc)
        return {"ok": True, "degraded": False, "signals": signals, "reason": "already-dead"}

    deadline = time.monotonic() + grace
    reaped = False
    while time.monotonic() < deadline:
        # Reap pemimpin begitu keluar: zombie tetap "hidup" bagi killpg(pgid, 0)
        # dan akan menahan grup lebih lama dari perlu.
        if proc is not None and not reaped and proc.poll() is not None:
            reaped = _reap(proc)
        if not group_alive(pgid):
            if proc is not None and not reaped:
                reaped = _reap(proc)
            return {"ok": True, "degraded": False, "signals": signals, "reaped": reaped,
                    "reason": "term-clean"}
        time.sleep(_POLL_S)

    try:
        os.killpg(pgid, signal.SIGKILL)
        signals.append("SIGKILL")
    except ProcessLookupError:
        pass

    # SIGKILL bersifat asinkron: tunggu grup benar-benar hilang (bounded)
    # supaya "nol proses tersisa" dapat dibuktikan (T4.5 DoD).
    settle_deadline = time.monotonic() + 5
    while time.monotonic() < settle_deadline:
        if proc is not None and not reaped and proc.poll() is not None:
            reaped = _reap(proc)
        if not group_alive(pgid):
            break
        time.sleep(_POLL_S)

    if proc is not None and not reaped:
        reaped = _reap(proc)
    return {"ok": not group_alive(pgid), "degraded": False, "signals": signals,
            "reaped": reaped, "reason": "killed"}


def _reap(proc) -> bool:
    """Reap leader bila handle tersedia, hindari zombie."""
    if proc is None:
        return False
    try:
        proc.wait(timeout=5)
        return True
    except subprocess.TimeoutExpired:  # pragma: no cover - pertahanan
        return False


def _terminate_fallback(proc) -> bool:
    """Windows fallback: terminasi proses tunggal (tanpa group) bila ada handle."""
    if proc is None:
        return False
    try:
        proc.terminate()
        proc.wait(timeout=5)
        return True
    except Exception:  # pragma: no cover - dev platform best-effort
        return False
