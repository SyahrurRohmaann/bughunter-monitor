"""CLI controlplane: token, migrate, backup, prune, api, orchestrator.

Kontrak M0: `python -m controlplane.cli --help` jalan.
T1.2 DoD: `cli migrate` dua kali idempoten (`schema_migrations` satu baris per versi).
"""

import argparse
import sys

from controlplane import __version__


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

    sub.add_parser("backup", help="backup harian control.db (retensi 14 salinan)")
    sub.add_parser("prune", help="prune event 30 hari / usage 90 hari (Q12)")
    sub.add_parser("api", help="jalankan FastAPI di 127.0.0.1:8791 (CP_PORT)")
    sub.add_parser("orchestrator", help="jalankan daemon penklaim + spawner")
    return parser


def cmd_migrate() -> int:
    from controlplane.db.migrate import migrate, applied_versions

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


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "migrate":
        return cmd_migrate()
    if args.command == "token":
        return cmd_token(args)
    print(f"controlplane v{__version__}: command `{args.command}` belum diimplementasikan (M0 scaffold).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
