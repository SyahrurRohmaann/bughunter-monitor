"""Tes PRAGMA + migrasi idempoten (T1.1, T1.2, T1.3).

DoD: WAL/busy_timeout/foreign_keys aktif; `cli migrate` dua kali idempoten
(`schema_migrations` satu baris per versi); 3 switch ada dengan nilai default.
"""

import sqlite3

import pytest

import controlplane.db.conn as conn_mod
from controlplane.db import migrate as migrate_mod
from controlplane.db.seed import seed_switches


@pytest.fixture()
def db_path(tmp_path):
    path = tmp_path / "control_test.db"
    conn_mod.DB_PATH = str(path)
    conn_mod._local.con = None  # paksa koneksi baru ke path ini
    return path


def _con(db_path):
    return conn_mod.get_conn()


def test_migrate_idempotent(db_path):
    fresh1 = migrate_mod.migrate()
    fresh2 = migrate_mod.migrate()
    # Daftar versi ikut bertambah setiap ada migrasi bernomor baru
    # (004 verifier tools N3, 005 finding dedup N8, 006 discovery N11,
    #  007 target management N15, 008 discovery prompts N17,
    #  009 operator auth N18, 014 policy_url + 015 anti-halusinasi N41).
    assert fresh1 == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]
    assert fresh2 == []  # idempoten: tidak ada yang baru diterapkan
    con = _con(db_path)
    versions = [row[0] for row in con.execute("SELECT version FROM schema_migrations ORDER BY version")]
    assert versions == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]


def test_pragma_aktif(db_path):
    migrate_mod.migrate()
    con = _con(db_path)
    assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert con.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert con.execute("PRAGMA busy_timeout").fetchone()[0] == 5000


def test_seed_switches(db_path):
    migrate_mod.migrate()
    switches = seed_switches()
    assert switches == {"scheduler_status": "active", "kill_switch_active": "0", "drain_mode": "0"}
    # idempoten: seeding kedua tidak mengubah nilai
    switches2 = seed_switches()
    assert switches2 == switches


def test_ddl_invariants_db_level(db_path):
    """Invarian DDL juga berlaku di migrasi (bukan hanya di doc)."""
    migrate_mod.migrate()
    con = _con(db_path)
    con.execute("INSERT INTO targets (id, program_name, platform, asset_type, primary_host, in_scope_hosts)"
                " VALUES ('t1','p','vdp','web','h.example','[]')")
    con.execute("INSERT INTO pipeline_events (target_id, run_id, agent_id, event_type, severity, payload)"
                " VALUES ('t1','r1','worker1','task.started','info','{}')")
    for sql in ("UPDATE pipeline_events SET severity='warn' WHERE id=1",
                "DELETE FROM pipeline_events WHERE id=1"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            con.execute(sql)
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO findings (id, target_id, title, bug_class, severity, status, poc_markdown,"
                    " verification_proof, raw_request_response, verified_at)"
                    " VALUES ('f1','t1','x','idor','high','valid','poc','','','2026-01-01')")
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO gate_approvals (id, target_id, gate_name, required_action)"
                    " VALUES ('g1','t1','registration_captcha','manual_token_input')")
        con.execute("INSERT INTO gate_approvals (id, target_id, gate_name, required_action)"
                    " VALUES ('g2','t1','registration_captcha','manual_token_input')")
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("UPDATE targets SET status='quarantined' WHERE id='t1'")
