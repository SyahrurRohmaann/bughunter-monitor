"""Koneksi SQLite WAL + PRAGMA (T1.1)."""

import os
import sqlite3
import threading
from pathlib import Path

# Default lintas-OS: `data/control.db` relatif root repo. Nilai POSIX lama
# (`/opt/data/control/control.db`) mematahkan setup di Windows/macOS dev
# (`sqlite3.OperationalError: unable to open database file`). Produksi Linux
# tetap memakai CP_DB_PATH (unit systemd mengatur EnvironmentFile).
DEFAULT_DB_PATH = str(Path(__file__).resolve().parents[2] / "data" / "control.db")

# Atribut modul dipertahankan agar kontrak tes (`monkeypatch.setattr(conn_mod,
# "DB_PATH", ...)`) dan CLI backup tetap jalan; get_conn membacanya saat
# dipanggil, bukan saat modul diimport.
DB_PATH = DEFAULT_DB_PATH

_local = threading.local()


def get_conn() -> sqlite3.Connection:
    """Koneksi per thread dengan PRAGMA wajib (F-01, F-02)."""
    con = getattr(_local, "con", None)
    if con is None:
        path = os.environ.get("CP_DB_PATH") or DB_PATH
        parent = Path(path).resolve().parent
        if not parent.is_dir():
            parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(path, timeout=5.0)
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
