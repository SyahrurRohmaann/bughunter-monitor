"""Tes `cli backup` dan `cli prune` (TN6.1, docs/03-database-schema.md §6, Q12).

Yang dibuktikan:
1. `backup` memakai API `sqlite3.Connection.backup()` (bukan copy file) dan
   menghasilkan file `control-YYYYMMDD-HHMMSS.db` yang bisa dibuka + berisi data;
2. retensi 14 salinan; salinan terbaru tidak pernah dihapus;
3. `--dry-run` tidak menyalin apa pun;
4. `prune --dry-run` menghitung dan **tidak** menghapus;
5. `prune` menghapus event > 30 hari tetapi mempertahankan severity error/critical;
6. trigger append-only `pipeline_events` TIDAK dimatikan dan event tetap utuh
   bila DELETE ditolak (aturan keras #8);
7. `usage_counters` > 90 hari dipangkas; transkrip run lama dipangkas kecuali
   run pada target dengan finding valid/submitted.
"""

from __future__ import annotations

import sqlite3

import pytest

import controlplane.cli as cli
from controlplane.db import migrate as migrate_mod


def _make_db(path) -> sqlite3.Connection:
    """DB termigrasi di path tertentu (langsung, tanpa monkeypatch global)."""
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    sql = (migrate_mod.MIGRATIONS_DIR / "001_init.sql").read_text(encoding="utf-8")
    con.executescript(sql)
    for version, name in migrate_mod.list_migrations():
        if version == 1:
            continue
        con.executescript((migrate_mod.MIGRATIONS_DIR / name).read_text(encoding="utf-8"))
        con.execute("INSERT OR IGNORE INTO schema_migrations (version) VALUES (?)", (version,))
    con.commit()
    return con


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db_path = tmp_path / "data" / "control.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    backup_dir = tmp_path / "backups"
    con = _make_db(db_path)
    monkeypatch.setenv("CP_DB_PATH", str(db_path))
    monkeypatch.setenv("CP_BACKUP_DIR", str(backup_dir))
    return {"con": con, "db_path": db_path, "backup_dir": backup_dir, "tmp": tmp_path}


# --- backup ------------------------------------------------------------------

def test_backup_menghasilkan_file_dan_isi_bisa_dibaca(env, capsys):
    env["con"].execute(
        "INSERT INTO targets (id, program_name, platform, asset_type, primary_host, in_scope_hosts)"
        " VALUES ('t1','Uji','independent','web','a.example.com','[\"*.example.com\"]')"
    )
    env["con"].commit()

    rc = cli.main(["backup"])
    out = capsys.readouterr().out
    assert rc == 0, out

    files = sorted(env["backup_dir"].glob("control-*.db"))
    assert len(files) == 1, out
    assert files[0].name.startswith("control-")
    assert len(files[0].stem.split("-")) == 3  # control-YYYYMMDD-HHMMSS

    check = sqlite3.connect(str(files[0]))
    try:
        assert check.execute("SELECT id FROM targets").fetchone()[0] == "t1"
    finally:
        check.close()


def test_backup_memakai_api_backup_bukan_copy(env, monkeypatch):
    """Seam: `Connection.backup` wajib dipanggil; `shutil.copy2` tidak dipakai."""
    called = {"backup": 0}

    real_connect = sqlite3.connect

    class SpyConnection(sqlite3.Connection):
        def backup(self, target, *a, **kw):
            called["backup"] += 1
            return super().backup(target, *a, **kw)

    def spy_connect(*args, **kwargs):
        kwargs["factory"] = SpyConnection
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", spy_connect)
    rc = cli.main(["backup"])
    assert rc == 0
    assert called["backup"] == 1, "backup wajib lewat sqlite3 Connection.backup()"


def test_backup_retensi_14_dan_terbaru_tidak_dihapus(env, capsys):
    # 15 salinan lama sudah ada -> setelah backup baru (16 total) tersisa 14.
    env["backup_dir"].mkdir(parents=True, exist_ok=True)
    for i in range(15):
        old = env["backup_dir"] / f"control-2020010{i % 10}-0000{i:02d}.db"
        old.write_bytes(b"")
    assert len(list(env["backup_dir"].glob("control-*.db"))) == 15

    rc = cli.main(["backup"])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert sorted(env["backup_dir"].glob("control-*.db")) != []
    files = sorted(env["backup_dir"].glob("control-*.db"))
    assert len(files) == cli.BACKUP_RETENTION, out
    # Salinan terbaru (yang baru dibuat) tetap ada dan bukan file kosong.
    newest = files[-1]
    assert newest.stat().st_size > 0


def test_backup_dry_run_tidak_menyalin(env, capsys):
    rc = cli.main(["backup", "--dry-run"])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert not env["backup_dir"].exists() or not list(env["backup_dir"].glob("control-*.db"))


def test_backup_gagal_bila_sumber_tidak_ada(env, capsys, monkeypatch):
    monkeypatch.setenv("CP_DB_PATH", str(env["tmp"] / "tidak-ada.db"))
    rc = cli.main(["backup"])
    assert rc == 1
    assert "sumber tidak ada" in capsys.readouterr().out


# --- prune: events -----------------------------------------------------------

def _seed_events(env):
    con = env["con"]
    con.execute(
        "INSERT INTO targets (id, program_name, platform, asset_type, primary_host, in_scope_hosts)"
        " VALUES ('t1','Uji','independent','web','a.example.com','[\"*.example.com\"]')"
    )
    old = "2020-01-01 00:00:00"
    rows = [
        ("info", old), ("warn", old), ("error", old), ("critical", old),
        ("info", "2099-01-01 00:00:00"),
    ]
    for sev, created in rows:
        con.execute(
            "INSERT INTO pipeline_events (target_id, agent_id, event_type, severity, payload, created_at)"
            " VALUES ('t1','uji','worker.heartbeat',?, '{}', ?)", (sev, created))
    con.commit()


def test_prune_dry_run_tidak_menghapus(env, capsys):
    _seed_events(env)
    before = env["con"].execute("SELECT COUNT(*) FROM pipeline_events").fetchone()[0]
    rc = cli.main(["prune", "--dry-run"])
    out = capsys.readouterr().out
    assert rc == 0, out
    after = env["con"].execute("SELECT COUNT(*) FROM pipeline_events").fetchone()[0]
    assert after == before == 5
    # Kandidat = event lama non-error/critical: info + warn = 2.
    assert "kandidat=2" in out, out


def test_prune_events_trigger_memblokir_delete_dan_event_utuh(env, capsys):
    """Aturan keras #8: DELETE ditolak trigger append-only; event TIDAK hilang."""
    _seed_events(env)
    rc = cli.main(["prune"])
    out = capsys.readouterr().out
    assert rc == 0, out

    # Trigger masih ada (tidak di-DROP).
    triggers = {r[0] for r in env["con"].execute(
        "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='pipeline_events'")}
    assert "pipeline_events_no_delete" in triggers

    # Semua 5 event utuh: laporan menyebut trigger menolak.
    count = env["con"].execute("SELECT COUNT(*) FROM pipeline_events").fetchone()[0]
    assert count == 5
    assert "DITOLAK trigger append-only" in out, out

    # DELETE manual masih ditolak -> trigger benar-benar aktif.
    with pytest.raises(sqlite3.IntegrityError):
        env["con"].execute("DELETE FROM pipeline_events WHERE severity='info'")


def test_prune_events_tanpa_trigger_menghapus_kecuali_error_critical(env, capsys):
    """Bila trigger tidak ada (DB non-produksi), seleksi retensi tetap benar.

    Trigger di-DROP hanya di tes ini untuk membuktikan SQL seleksi; bukan
    perilaku `prune` (prune tidak pernah DROP TRIGGER).
    """
    _seed_events(env)
    env["con"].execute("DROP TRIGGER pipeline_events_no_delete")
    env["con"].commit()

    rc = cli.main(["prune"])
    out = capsys.readouterr().out
    assert rc == 0, out
    rows = env["con"].execute("SELECT severity FROM pipeline_events").fetchall()
    kept = sorted(r[0] for r in rows)
    # info/warn lama terhapus; error/critical lama dan info baru bertahan.
    assert kept == ["critical", "error", "info"], out


# --- prune: usage & transkrip ------------------------------------------------

def test_prune_usage_90_hari(env, capsys):
    con = env["con"]
    con.execute("INSERT INTO usage_counters (window_start, provider) VALUES ('2020-01-01 00:00:00','p')")
    con.execute("INSERT INTO usage_counters (window_start, provider) VALUES ('2099-01-01 00:00:00','p')")
    con.commit()
    rc = cli.main(["prune"])
    assert rc == 0
    rows = con.execute("SELECT window_start FROM usage_counters").fetchall()
    assert [r[0] for r in rows] == ["2099-01-01 00:00:00"]


def test_prune_transkrip_menghormati_finding_valid(env, capsys):
    con = env["con"]
    con.executescript(
        "INSERT INTO targets (id, program_name, platform, asset_type, primary_host, in_scope_hosts)"
        " VALUES ('t1','Uji','independent','web','a.example.com','[\"*.example.com\"]');"
        "INSERT INTO targets (id, program_name, platform, asset_type, primary_host, in_scope_hosts)"
        " VALUES ('t2','Uji2','independent','web','b.example.com','[\"*.example.com\"]');"
    )
    # t1 punya finding valid -> transkrip harus bertahan.
    con.execute(
        "INSERT INTO findings (id, target_id, title, bug_class, severity, status, poc_markdown,"
        " raw_request_response, verification_proof, verified_at)"
        " VALUES ('f1','t1','X','xss','high','valid','p','raw','proof','2026-01-01 00:00:00')")
    for run_id, target in (("r1", "t1"), ("r2", "t2")):
        con.execute(
            "INSERT INTO worker_runs (id, target_id, role, status, started_at, ended_at)"
            " VALUES (?,?,'worker','succeeded','2020-01-01 00:00:00','2020-01-01 01:00:00')",
            (run_id, target))
        con.execute(
            "INSERT INTO agent_messages (run_id, seq, role, content) VALUES (?,0,'user','hi')",
            (run_id,))
        con.execute(
            "INSERT INTO tool_invocations (run_id, seq, tool_name, args)"
            " VALUES (?,0,'list_areas','{}')", (run_id,))
    con.commit()

    rc = cli.main(["prune"])
    out = capsys.readouterr().out
    assert rc == 0, out
    remaining = {r[0] for r in con.execute("SELECT run_id FROM agent_messages")}
    assert remaining == {"r1"}, out
    tools = {r[0] for r in con.execute("SELECT run_id FROM tool_invocations")}
    assert tools == {"r1"}, out


def test_prune_lanjut_walau_event_diblokir_trigger(env, capsys):
    """Trigger menolak DELETE event tidak boleh membatalkan pemangkasan tabel lain."""
    con = env["con"]
    con.execute(
        "INSERT INTO targets (id, program_name, platform, asset_type, primary_host, in_scope_hosts)"
        " VALUES ('t1','Uji','independent','web','a.example.com','[\"*.example.com\"]')")
    con.execute(
        "INSERT INTO pipeline_events (target_id, agent_id, event_type, severity, payload, created_at)"
        " VALUES ('t1','uji','worker.heartbeat','info','{}','2020-01-01 00:00:00')")
    con.execute(
        "INSERT INTO usage_counters (window_start, provider) VALUES ('2020-01-01 00:00:00','p')")
    con.execute(
        "INSERT INTO worker_runs (id, target_id, role, status, started_at, ended_at)"
        " VALUES ('r1','t1','worker','succeeded','2020-01-01 00:00:00','2020-01-01 01:00:00')")
    con.execute("INSERT INTO agent_messages (run_id, seq, role, content) VALUES ('r1',0,'user','x')")
    con.commit()

    rc = cli.main(["prune"])
    out = capsys.readouterr().out
    assert rc == 0, out
    # Event tetap (trigger), tetapi usage + transkrip tetap dipangkas.
    assert con.execute("SELECT COUNT(*) FROM pipeline_events").fetchone()[0] == 1
    assert con.execute("SELECT COUNT(*) FROM usage_counters").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM agent_messages").fetchone()[0] == 0
    assert "DITOLAK trigger append-only" in out, out


def test_prune_dry_run_tidak_menghapus_transkrip(env, capsys):
    con = env["con"]
    con.execute(
        "INSERT INTO targets (id, program_name, platform, asset_type, primary_host, in_scope_hosts)"
        " VALUES ('t2','Uji2','independent','web','b.example.com','[\"*.example.com\"]')")
    con.execute(
        "INSERT INTO worker_runs (id, target_id, role, status, started_at, ended_at)"
        " VALUES ('r2','t2','worker','succeeded','2020-01-01 00:00:00','2020-01-01 01:00:00')")
    con.execute("INSERT INTO agent_messages (run_id, seq, role, content) VALUES ('r2',0,'user','hi')")
    con.commit()
    rc = cli.main(["prune", "--dry-run"])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert con.execute("SELECT COUNT(*) FROM agent_messages").fetchone()[0] == 1
    assert "agent_messages=1" in out, out
