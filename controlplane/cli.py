"""CLI controlplane: token, migrate, backup, prune, api, orchestrator.

Kontrak M0: `python -m controlplane.cli --help` jalan.
T1.2 DoD: `cli migrate` dua kali idempoten (`schema_migrations` satu baris per versi).
"""

import argparse
import sys

from controlplane import __version__

# --- retensi & backup (TN6.1, docs/03-database-schema.md §6, Q12) -------------
BACKUP_RETENTION = 14          # jumlah salinan yang disimpan
BACKUP_PREFIX = "control-"
BACKUP_GLOB = "control-*.db"
EVENT_RETENTION_DAYS = 30      # pipeline_events; error/critical dikecualikan
USAGE_RETENTION_DAYS = 90      # usage_counters
TRANSCRIPT_RETENTION_DAYS = 30  # agent_messages + tool_invocations per run selesai


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="controlplane.cli",
        description="Control plane pipeline audit keamanan otonom.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("migrate", help="jalankan migrasi DB bernomor di controlplane/db/migrations/")

    token = sub.add_parser("token", help="kelola api_tokens (sha256; token mentah tampil sekali)")
    token_sub = token.add_subparsers(dest="token_command", required=True)
    create = token_sub.add_parser("create", help="buat token baru")
    create.add_argument("--name", required=True)
    create.add_argument("--role", required=True, choices=["operator", "worker", "verifier", "viewer"])
    revoke = token_sub.add_parser("revoke", help="cabut token")
    revoke.add_argument("--id", required=True)

    set_password = sub.add_parser(
        "set-password",
        help="set/update password login operator (N18; dibaca stdin tanpa echo)")
    set_password.add_argument("--username", default="operator",
                              help="username operator (default: operator)")

    backup = sub.add_parser("backup", help="backup harian control.db (retensi 14 salinan)")
    backup.add_argument("--dry-run", action="store_true",
                        help="hitung saja: tidak menyalin DB dan tidak memangkas salinan")
    prune = sub.add_parser("prune", help="prune event 30 hari / usage 90 hari (Q12)")
    prune.add_argument("--dry-run", action="store_true",
                       help="hitung baris yang akan dihapus tanpa menghapus apa pun")
    secret_dir = sub.add_parser(
        "secret-dir-check",
        help="periksa CP_SECRETS_DIR (mode 0700, writable) tanpa membaca isi key")
    secret_dir.add_argument("--create", action="store_true",
                            help="buat direktori (mode 0700) bila belum ada")
    sub.add_parser("api", help="jalankan FastAPI di 127.0.0.1:8791 (CP_PORT)")
    sub.add_parser("orchestrator", help="jalankan daemon penklaim + spawner")
    vrt_check = sub.add_parser(
        "vrt-check",
        help="validasi node VRT di report md terhadap taksonomi resmi (exit 0/1/2)")
    vrt_check.add_argument("report", help="path report .md")
    vrt_check.add_argument("--version", default="1.19", dest="vrt_version")
    return parser


def cmd_migrate() -> int:
    from controlplane.db.migrate import applied_versions, migrate

    fresh = migrate()
    applied = applied_versions()
    print(f"migrate: baru diterapkan={fresh or 'tidak ada'}; applied={applied}")
    return 0


def cmd_token(args: argparse.Namespace) -> int:
    from controlplane.api.auth import create_token, revoke_token

    if args.token_command == "create":
        token, row = create_token(args.name, args.role)
        print(f"TOKEN (tampil sekali): {token}")
        print(f"disimpan sha256: name={row['name']} role={row['role']} id={row['id']}")
        return 0
    ok = revoke_token(args.id)
    print(f"revoke id={args.id}: {'ok' if ok else 'tidak ditemukan'}")
    return 0 if ok else 1


def _read_password_stdin() -> str:
    """Baca password dari stdin TANPA echo (tty: getpass; pipe: readline)."""
    import getpass

    if sys.stdin.isatty():
        return getpass.getpass("password: ")
    return sys.stdin.readline().rstrip("\r\n")


def cmd_set_password(args: argparse.Namespace) -> int:
    """N18: set/update password operator. Password tidak pernah di-print.

    Idempoten: user belum ada -> INSERT; sudah ada -> UPDATE password_hash.
    """
    import uuid

    from controlplane.api.passwords import hash_password

    username = args.username.strip()
    if not username:
        print("set-password: username tidak boleh kosong")
        return 2
    password = _read_password_stdin()
    if len(password) < 8:
        print("set-password: password minimal 8 karakter")
        return 2

    from controlplane.db.conn import get_conn, now_utc

    con = get_conn()
    existing = con.execute("SELECT id FROM operator_users WHERE username = ?",
                           (username,)).fetchone()
    now = now_utc()
    if existing is None:
        con.execute(
            "INSERT INTO operator_users (id, username, password_hash, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (str(uuid.uuid4()), username, hash_password(password), now, now),
        )
    else:
        con.execute(
            "UPDATE operator_users SET password_hash = ?, updated_at = ? WHERE id = ?",
            (hash_password(password), now, existing["id"]),
        )
    con.commit()
    print(f"password diset untuk {username}")
    return 0


def cmd_secret_dir_check(args: argparse.Namespace) -> int:
    """Diagnostik direktori rahasia. Tidak pernah membaca/mencetak isi key."""
    import os

    from controlplane import secrets as secret_store

    base = secret_store.secrets_dir()
    if args.create and not base.exists():
        base.mkdir(parents=True, exist_ok=True)
    info = secret_store.check_secrets_dir(base)
    print(f"CP_SECRETS_DIR={info['path']}")
    print(f"exists={info['exists']} writable={info['writable']} files={info['files']} "
          f"mode={info['mode']}")

    # Mode 0700 hanya bermakna di POSIX; Windows tidak menyimpan bit itu.
    ok = info["exists"] and info["writable"]
    if os.name == "posix":
        ok = ok and info["mode"] == "0o700"
        if info["mode"] != "0o700":
            print("PERINGATAN: mode direktori bukan 0700 — rahasia bisa dibaca user lain")
    else:
        print("catatan: pemeriksaan mode 0700 dilewati (Windows tidak menyimpan mode POSIX)")
    return 0 if ok else 1


def _resolved_db_path() -> str:
    """CP_DB_PATH (env) bila ada, selain itu nilai modul `db.conn.DB_PATH`.

    Membaca ulang env saat runtime membuat `cli` bisa diuji tanpa reload modul.
    """
    import os

    import controlplane.db.conn as conn_mod

    return os.environ.get("CP_DB_PATH") or conn_mod.DB_PATH


def _backup_dir(db_path: str):
    """CP_BACKUP_DIR (env) atau `<dir DB>/backups` (default TN6.1)."""
    import os
    from pathlib import Path

    configured = os.environ.get("CP_BACKUP_DIR")
    if configured:
        return Path(configured)
    return Path(db_path).resolve().parent / "backups"


def _connect(path: str):
    """Koneksi langsung ke satu file DB (bukan koneksi thread-local aplikasi)."""
    import sqlite3

    con = sqlite3.connect(path, timeout=5.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=5000")
    return con


def cmd_backup(args: argparse.Namespace) -> int:
    """Salin control.db via API `sqlite3.Connection.backup()` dan pangkas retensi.

    Menyalin file DB WAL dengan `shutil.copy2` menghasilkan salinan yang bisa
    rusak (halaman WAL belum tentu ikut). API backup SQLite mengambil snapshot
    konsisten walau ada penulis aktif — ini wajib, bukan preferensi.
    """
    import datetime
    import sqlite3
    from pathlib import Path

    db_path = _resolved_db_path()
    source = Path(db_path)
    if not source.is_file():
        print(f"backup: sumber tidak ada: {db_path}")
        return 1

    dest_dir = _backup_dir(db_path)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S")
    target = dest_dir / f"{BACKUP_PREFIX}{stamp}.db"

    if getattr(args, "dry_run", False):
        print(f"backup (dry-run): akan menyalin {db_path} -> {target}")
        existing = sorted(dest_dir.glob(BACKUP_GLOB)) if dest_dir.is_dir() else []
        would_prune = max(0, len(existing) + 1 - BACKUP_RETENTION)
        print(f"backup (dry-run): {len(existing)} salinan ada; akan dipangkas={would_prune}")
        return 0

    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        src_con = _connect(db_path)
        try:
            dst_con = sqlite3.connect(str(target))
            try:
                src_con.backup(dst_con)
            finally:
                dst_con.close()
        finally:
            src_con.close()
    except (OSError, sqlite3.Error) as exc:
        print(f"backup: gagal: {exc.__class__.__name__}: {exc}")
        return 1

    print(f"backup: tersimpan {target}")

    copies = sorted(dest_dir.glob(BACKUP_GLOB))
    pruned = 0
    # Jangan pernah menghapus salinan terbaru yang baru dibuat (target); sisa
    # tertua dipangkas sampai tersisa BACKUP_RETENTION.
    for old in copies[:-BACKUP_RETENTION] if len(copies) > BACKUP_RETENTION else []:
        if old.resolve() == target.resolve():
            continue
        try:
            old.unlink()
            pruned += 1
        except OSError as exc:
            print(f"backup: gagal menghapus {old}: {exc.__class__.__name__}")
    print(f"backup: retensi {BACKUP_RETENTION}; dipangkas={pruned}; tersisa={len(copies) - pruned}")
    return 0


def _prune_pipeline_events(con, dry_run: bool) -> dict:
    """Hapus event > 30 hari KECUALI severity error/critical.

    `pipeline_events` punya trigger append-only (aturan keras #8). Bila DELETE
    ditolak trigger, event dibiarkan utuh — trigger TIDAK dimatikan, tidak ada
    `DROP TRIGGER`/`PRAGMA writable_schema`. Ini keputusan sadar.
    """
    import sqlite3

    where = ("created_at < datetime('now', ?)"
             " AND severity NOT IN ('error','critical')")
    param = f"-{EVENT_RETENTION_DAYS} days"
    candidates = con.execute(
        f"SELECT COUNT(*) FROM pipeline_events WHERE {where}", (param,)).fetchone()[0]
    result = {"candidates": int(candidates), "deleted": 0, "blocked": False}
    if dry_run:
        return result
    try:
        con.execute(f"DELETE FROM pipeline_events WHERE {where}", (param,))
        con.commit()
        result["deleted"] = int(candidates)
    except sqlite3.Error as exc:
        # Trigger menolak DELETE: rollback transaksi statement yang abort,
        # biarkan event utuh, laporkan sebagai fakta (bukan kegagalan).
        con.rollback()
        result["blocked"] = True
        result["error"] = str(exc)
    return result


def _prune_usage(con, dry_run: bool) -> dict:
    param = f"-{USAGE_RETENTION_DAYS} days"
    where = "window_start < datetime('now', ?)"
    candidates = con.execute(
        f"SELECT COUNT(*) FROM usage_counters WHERE {where}", (param,)).fetchone()[0]
    if not dry_run:
        con.execute(f"DELETE FROM usage_counters WHERE {where}", (param,))
        con.commit()
    return {"candidates": int(candidates), "deleted": 0 if dry_run else int(candidates)}


def _transcript_candidate_runs(con) -> list:
    """Run selesai (>30 hari) yang target-nya TIDAK punya finding valid/submitted.

    `findings` tidak punya kolom `run_id` (03-database-schema.md §1), jadi
    "run yang punya finding valid/submitted" diterjemahkan ke tingkat target:
    transkrip run pada target dengan finding `valid`/`submitted` adalah bukti
    verifikasi dan tidak boleh dipangkas.
    """
    rows = con.execute(
        "SELECT r.id AS run_id, r.target_id"
        " FROM worker_runs r"
        " WHERE r.status <> 'running'"
        "   AND r.ended_at IS NOT NULL"
        "   AND r.ended_at < datetime('now', ?)"
        "   AND NOT EXISTS (SELECT 1 FROM findings f"
        "                   WHERE f.target_id = r.target_id"
        "                     AND f.status IN ('valid','submitted'))",
        (f"-{TRANSCRIPT_RETENTION_DAYS} days",),
    ).fetchall()
    return rows


def _prune_transcripts(con, dry_run: bool) -> dict:
    runs = _transcript_candidate_runs(con)
    run_ids = [r["run_id"] for r in runs]
    if not run_ids:
        return {"runs": 0, "agent_messages": 0, "tool_invocations": 0}
    placeholders = ",".join("?" for _ in run_ids)
    msgs = con.execute(
        f"SELECT COUNT(*) FROM agent_messages WHERE run_id IN ({placeholders})",
        run_ids).fetchone()[0]
    tools = con.execute(
        f"SELECT COUNT(*) FROM tool_invocations WHERE run_id IN ({placeholders})",
        run_ids).fetchone()[0]
    if not dry_run:
        con.execute(f"DELETE FROM agent_messages WHERE run_id IN ({placeholders})", run_ids)
        con.execute(f"DELETE FROM tool_invocations WHERE run_id IN ({placeholders})", run_ids)
        con.commit()
    return {"runs": len(run_ids), "agent_messages": int(msgs), "tool_invocations": int(tools)}


def cmd_prune(args: argparse.Namespace) -> int:
    """Retensi Q12: event 30 hari (kecuali error/critical), usage 90 hari, transkrip run lama."""
    import sqlite3
    from pathlib import Path

    db_path = _resolved_db_path()
    if not Path(db_path).is_file():
        print(f"prune: DB tidak ada: {db_path}")
        return 1
    dry_run = bool(getattr(args, "dry_run", False))

    con = _connect(db_path)
    try:
        events = _prune_pipeline_events(con, dry_run)
        usage = _prune_usage(con, dry_run)
        transcript = _prune_transcripts(con, dry_run)
    except sqlite3.Error as exc:
        print(f"prune: gagal: {exc.__class__.__name__}: {exc}")
        return 1
    finally:
        con.close()

    label = " (dry-run)" if dry_run else ""
    print(f"prune{label}: pipeline_events kandidat={events['candidates']} "
          f"dihapus={events['deleted']}")
    if events.get("blocked"):
        print(f"prune{label}: pipeline_events DELETE DITOLAK trigger append-only "
              f"({events.get('error')}); event dibiarkan utuh (aturan keras #8)")
    print(f"prune{label}: usage_counters kandidat={usage['candidates']} "
          f"dihapus={usage['deleted']}")
    print(f"prune{label}: transkrip run={transcript['runs']} "
          f"agent_messages={transcript['agent_messages']} "
          f"tool_invocations={transcript['tool_invocations']}")
    return 0


def _run_api() -> int:
    import os

    import uvicorn

    port = int(os.environ.get("CP_PORT", "8791"))
    bind = os.environ.get("CP_BIND", "127.0.0.1")
    uvicorn.run("controlplane.api.main:app", host=bind, port=port)
    return 0


def _run_orchestrator() -> int:
    from controlplane.orchestrator import recovery
    from controlplane.orchestrator.loop import run_forever

    summary = recovery.recover()
    # Kunci return `recover()` adalah "orphaned" (bukan "orphaned_runs", yang
    # hanya nama field payload event).
    print(f"orchestrator: recovery orphaned={summary.get('orphaned', [])} "
          f"failed_cycles={summary.get('failed_cycles', 0)}")
    run_forever()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "migrate":
        return cmd_migrate()
    if args.command == "token":
        return cmd_token(args)
    if args.command == "set-password":
        return cmd_set_password(args)
    if args.command == "secret-dir-check":
        return cmd_secret_dir_check(args)
    if args.command == "backup":
        return cmd_backup(args)
    if args.command == "prune":
        return cmd_prune(args)
    if args.command == "api":
        return _run_api()
    if args.command == "orchestrator":
        return _run_orchestrator()
    if args.command == "vrt-check":
        from controlplane.verifier.vrt import main as vrt_main
        return vrt_main(["vrt-check", args.report, "--version", args.vrt_version])
    print(f"controlplane v{__version__}: command `{args.command}` belum diimplementasikan (M0 scaffold).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
