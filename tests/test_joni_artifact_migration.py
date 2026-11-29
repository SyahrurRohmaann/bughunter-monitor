"""Migrasi artefak joni targets.json -> candidate_targets (migrasi 006).

Offline penuh: DB fresh per tes, tidak menyentuh data produksi.
"""

from __future__ import annotations

import json

import pytest

import controlplane.db.conn as conn_mod
from controlplane.db import migrate as migrate_mod
from controlplane.migrate_joni_artifacts import migrate, normalize

ENTRY = {
    "slug": "lime",
    "program": "lime",
    "platform": "bugcrowd",
    "asset_type": "web",
    "primary_host": "help.lime.bike",
    "scope_url": "https://bugcrowd.com/engagements/lime",
    "status": "pending",
    "program_type": "Bug Bounty",
    "rules_status": "fetched",
    "api_targets": ["https://external-api.lime.bike", "https://admintool.lime.bike/api"],
    "web_targets": ["https://web-production.lime.bike", "https://www.li.me"],
    "refill_source": "bounty-targets-data",
    "notes": "wildcard out-of-scope; only explicit hosts authorized",
}


@pytest.fixture()
def fresh(tmp_path, monkeypatch):
    path = tmp_path / "control_joni.db"
    monkeypatch.setattr(conn_mod, "DB_PATH", str(path))
    conn_mod._local.con = None
    migrate_mod.migrate()
    return path


def test_normalize_extracts_hosts_without_duplicates():
    row = normalize(ENTRY)
    assert row is not None
    hosts = json.loads(row["in_scope_hosts"])
    assert hosts == sorted({
        "help.lime.bike", "external-api.lime.bike", "admintool.lime.bike",
        "web-production.lime.bike", "www.li.me",
    })
    assert row["program_type"] == "bug bounty"
    assert row["platform"] == "bugcrowd"
    assert "wildcard out-of-scope" in row["intel_policy_md"]
    assert row["login_gate"] == "unknown"  # tidak menebak gate dari rules_status


def test_dry_run_does_not_write(tmp_path, fresh):
    src = tmp_path / "targets.json"
    src.write_text(json.dumps({"entries": [ENTRY]}), encoding="utf-8")
    result = migrate(conn_mod.get_conn(), src, apply=False)
    assert result["inserted"] == 1
    assert result["applied"] is False
    rows = conn_mod.get_conn().execute("SELECT * FROM candidate_targets").fetchall()
    assert rows == []


def test_apply_creates_unprobed_candidates_and_audit(tmp_path, fresh):
    src = tmp_path / "targets.json"
    entries = [ENTRY, {**ENTRY, "slug": "kite", "platform": "hackerone"}]
    src.write_text(json.dumps({"entries": entries}), encoding="utf-8")
    con = conn_mod.get_conn()
    result = migrate(con, src, apply=True)
    assert result["inserted"] == 2
    rows = con.execute("SELECT id, state, probe_state, source FROM candidate_targets ORDER BY id").fetchall()
    assert len(rows) == 2
    assert all(r["state"] == "new" and r["probe_state"] == "unprobed" for r in rows)
    assert all(r["source"] == "hermes-joni-targets-json" for r in rows)
    assert con.execute("SELECT COUNT(*) FROM discovery_runs").fetchone()[0] == 1
    ev = con.execute("SELECT event_type FROM pipeline_events WHERE event_type='discovery.run'").fetchall()
    assert len(ev) == 1
    # unprobed DILARANG masuk pool ranking (koreksi review #1)
    from controlplane.orchestrator.discovery import rank_pool
    assert rank_pool(con) == []


def test_apply_is_idempotent(tmp_path, fresh):
    src = tmp_path / "targets.json"
    src.write_text(json.dumps({"entries": [ENTRY]}), encoding="utf-8")
    con = conn_mod.get_conn()
    first = migrate(con, src, apply=True)
    second = migrate(con, src, apply=True)
    assert first["inserted"] == 1
    assert second["inserted"] == 0
    assert second["filled"] == 1
    assert con.execute("SELECT COUNT(*) FROM candidate_targets").fetchone()[0] == 1


def test_invalid_platform_is_skipped(tmp_path, fresh):
    src = tmp_path / "targets.json"
    src.write_text(json.dumps({"entries": [{**ENTRY, "platform": "unknown-site"}]}), encoding="utf-8")
    con = conn_mod.get_conn()
    result = migrate(con, src, apply=True)
    assert result["inserted"] == 0
    assert result["skipped"][0]["gate"] == "invalid"
    assert con.execute("SELECT COUNT(*) FROM candidate_targets").fetchone()[0] == 0
