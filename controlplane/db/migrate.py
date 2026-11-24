"""Migrasi DB bernomor (T1.2).

Aturan keras #7: perubahan skema hanya lewat file migrasi bernomor di
`controlplane/db/migrations/`, dicatat di `schema_migrations`. Tanpa DDL
ad-hoc di runtime. Migrasi idempoten: `INSERT OR IGNORE` setelah eksekusi
berhasil dalam satu transaksi (docs/03-database-schema.md §4).
"""

import sqlite3
from pathlib import Path

from controlplane.db.conn import get_conn

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def list_migrations() -> list[tuple[int, str]]:
    """Daftar (version, filename) terurut dari direktori migrations."""
    out = []
    for p in sorted(MIGRATIONS_DIR.glob("*.sql")):
        stem = p.name.split("_")[0]
        if stem.isdigit():
            out.append((int(stem), p.name))
    return sorted(out)


def ensure_migrations_table() -> None:
    """Buat tabel pencatat migrasi bila belum ada (pra-001, bukan DDL ad-hoc).

    `schema_migrations` adalah tabel buku besar migrasi itu sendiri; tabel ini
    harus ada sebelum migrasi pertama dibaca. DDL-nya identik dengan yang
    ada di `001_init.sql` §10, jadi tidak menambah skema baru.
    """
    con = get_conn()
    con.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        " version INTEGER PRIMARY KEY,"
        " applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
    )
    con.commit()


def migrate() -> list[int]:
    """Jalankan migrasi yang belum diterapkan. Idempoten.

    Return: list versi yang baru diterapkan pada panggilan ini.
    """
    con = get_conn()
    ensure_migrations_table()
    applied: set[int] = {
        row["version"] for row in con.execute("SELECT version FROM schema_migrations")
    }
    fresh: list[int] = []
    for version, filename in list_migrations():
        if version in applied:
            continue
        sql = (MIGRATIONS_DIR / filename).read_text(encoding="utf-8")
        con.execute("BEGIN IMMEDIATE")
        try:
            con.executescript(sql)
            con.execute("INSERT OR IGNORE INTO schema_migrations (version) VALUES (?)", (version,))
            con.commit()
        except sqlite3.Error:
            con.rollback()
            raise
        fresh.append(version)
    return fresh


def applied_versions() -> list[int]:
    con = get_conn()
    return [row["version"] for row in con.execute("SELECT version FROM schema_migrations ORDER BY version")]
