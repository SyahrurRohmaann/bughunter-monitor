"""Seed runtime switches (T1.3).

3 switch ada dengan nilai default (docs/03-database-schema.md §1
`runtime_switches` INSERT OR IGNORE). Idempoten.
"""

from controlplane.db.conn import get_conn

DEFAULT_SWITCHES = [
    ("scheduler_status", "active"),
    ("kill_switch_active", "0"),
    ("drain_mode", "0"),
]


def seed_switches() -> dict[str, str]:
    """Pastikan 3 switch default ada. Return keadaan setelah seeding."""
    con = get_conn()
    con.executemany(
        "INSERT OR IGNORE INTO runtime_switches (key, value) VALUES (?, ?)",
        DEFAULT_SWITCHES,
    )
    con.commit()
    return get_switches()


def get_switches() -> dict[str, str]:
    con = get_conn()
    return {row["key"]: row["value"] for row in con.execute("SELECT key, value FROM runtime_switches")}
