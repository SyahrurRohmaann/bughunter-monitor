"""Koneksi SQLite WAL + PRAGMA (T1.1).

Satu koneksi per thread; WAL, busy_timeout=5000, foreign_keys=ON
selalu aktif (docs/03-database-schema.md §1 header PRAGMA).
"""

from controlplane.db import conn as _conn
from controlplane.db.conn import DEFAULT_DB_PATH, get_conn, now_utc

#: Alias keterbacaan: klien lama mengimport DB_PATH dari paket ini.
DB_PATH = _conn.DB_PATH

__all__ = ["DEFAULT_DB_PATH", "DB_PATH", "get_conn", "now_utc"]
