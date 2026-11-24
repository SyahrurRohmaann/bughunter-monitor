"""Koneksi SQLite WAL + PRAGMA (T1.1).

Satu koneksi per thread; WAL, busy_timeout=5000, foreign_keys=ON
selalu aktif (docs/03-database-schema.md §1 header PRAGMA).
"""

import os
import sqlite3
import threading

DB_PATH = os.environ.get("CP_DB_PATH", "/opt/data/control/control.db")

_local = threading.local()


def get_conn() -> sqlite3.Connection:
    """Koneksi per thread dengan PRAGMA wajib (F-01, F-02)."""
    con = getattr(_local, "con", None)
    if con is None:
        con = sqlite3.connect(DB_PATH, timeout=5.0)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=5000")
        con.execute("PRAGMA synchronous=NORMAL")
        con.execute("PRAGMA foreign_keys=ON")
        _local.con = con
    return con


def now_utc() -> str:
    """UTC ISO-8601 akhiran Z (02-technical-design.md §1)."""
    import datetime

    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
