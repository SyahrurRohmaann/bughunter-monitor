"""Tes invarian DDL agent runtime (TN0.2, 03-database-schema.md Â§2).

Dua lapis:
1. DDL dieksekusi di DB memori â€” constraint diuji NEGATIF (harus menolak).
2. Migrasi nyata lewat `migrate()` â€” idempoten dan additive terhadap data lama.

Setiap tes negatif memakai `pytest.raises(sqlite3.IntegrityError)`; tidak ada
assertion yang dilonggarkan agar hijau.
"""

from __future__ import annotations

import sqlite3

import pytest

import controlplane.db.conn as conn_mod
from controlplane.db.migrate import MIGRATIONS_DIR, applied_versions, migrate

MIGRATION = MIGRATIONS_DIR / "003_agent_runtime.sql"


@pytest.fixture()
def con():
    """DB memori dengan 001 + 003 dieksekusi (tanpa 002: rebuild targets tidak relevan)."""
    c = sqlite3.connect(":memory:")
    c.execute("PRAGMA foreign_keys=ON")
    c.executescript((MIGRATIONS_DIR / "001_init.sql").read_text(encoding="utf-8"))
    c.executescript(MIGRATION.read_text(encoding="utf-8"))
    yield c
    c.close()


def _target(c, tid="t1"):
    c.execute(
        "INSERT INTO targets (id, program_name, platform, asset_type, primary_host, in_scope_hosts)"
        " VALUES (?, 'P', 'vdp', 'web', 'h.example', '[]')", (tid,))


def _run(c, rid="r1", tid="t1"):
    _target(c, tid)
    c.execute("INSERT INTO worker_runs (id, target_id, role, status) VALUES (?, ?, 'worker', 'running')",
              (rid, tid))


def _provider(c, pid="p1", name="prov-1", key_ref="/tmp/provider-p1.key"):
    c.execute(
        "INSERT INTO model_providers (id, name, base_url, api_key_ref) VALUES (?, ?, ?, ?)",
        (pid, name, "http://127.0.0.1:9/v1", key_ref))


# --- struktur -----------------------------------------------------------------

def test_lima_tabel_dan_tiga_kolom_worker_runs_ada(con):
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"model_providers", "model_catalog", "role_settings",
            "agent_messages", "tool_invocations"} <= tables

    cols = {r[1] for r in con.execute("PRAGMA table_info(worker_runs)")}
    assert {"provider_id", "model_id", "agent_config"} <= cols


def test_model_providers_tidak_punya_kolom_api_key(con):
    cols = {r[1] for r in con.execute("PRAGMA table_info(model_providers)")}
    assert "api_key" not in cols, "aturan keras #6: tidak boleh ada kolom api_key"
    assert "api_key_ref" in cols


def test_model_providers_api_key_ref_wajib_dan_non_kosong(con):
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO model_providers (id, name, base_url, api_key_ref)"
                    " VALUES ('x', 'n', 'http://h/v1', '')")
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO model_providers (id, name, base_url)"
                    " VALUES ('y', 'n2', 'http://h/v1')")  # api_key_ref NOT NULL


def test_model_providers_nama_unik(con):
    _provider(con, "p1", "sama")
    with pytest.raises(sqlite3.IntegrityError):
        _provider(con, "p2", "sama")


def test_model_providers_api_mode_enum(con):
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO model_providers (id, name, base_url, api_key_ref, api_mode)"
                    " VALUES ('x', 'n', 'http://h/v1', '/k', 'completion')")


# --- role_settings ------------------------------------------------------------

def test_role_settings_enum_dan_temperature(con):
    _provider(con)
    for bad_role in ("supervisor", "worker ", "Worker"):
        with pytest.raises(sqlite3.IntegrityError):
            con.execute(
                "INSERT INTO role_settings (role, provider_id, model_id) VALUES (?, 'p1', 'm')",
                (bad_role,))
    for bad_temp in (-0.1, 2.1):
        with pytest.raises(sqlite3.IntegrityError):
            con.execute(
                "INSERT INTO role_settings (role, provider_id, model_id, temperature)"
                " VALUES ('worker', 'p1', 'm', ?)", (bad_temp,))
    for good in ("worker", "verifier", "judge", "triage"):
        con.execute("DELETE FROM role_settings")
        con.execute("INSERT INTO role_settings (role, provider_id, model_id) VALUES (?, 'p1', 'm')",
                    (good,))


def test_role_settings_temperature_batas_diterima(con):
    _provider(con)
    for temp in (0, 1.2, 2):
        con.execute("DELETE FROM role_settings")
        con.execute("INSERT INTO role_settings (role, provider_id, model_id, temperature)"
                    " VALUES ('worker', 'p1', 'm', ?)", (temp,))


def test_role_settings_fk_restrict_mencegah_delete_provider(con):
    _provider(con)
    con.execute("INSERT INTO role_settings (role, provider_id, model_id) VALUES ('worker', 'p1', 'm')")
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("DELETE FROM model_providers WHERE id = 'p1'")


def test_role_settings_max_steps_positif(con):
    _provider(con)
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO role_settings (role, provider_id, model_id, max_steps)"
                    " VALUES ('worker', 'p1', 'm', 0)")


def test_model_catalog_cascade_delete(con):
    _provider(con)
    con.execute("INSERT INTO model_catalog (provider_id, model_id) VALUES ('p1', 'm')")
    con.execute("DELETE FROM model_providers WHERE id = 'p1'")
    assert con.execute("SELECT COUNT(*) FROM model_catalog").fetchone()[0] == 0


# --- agent_messages -----------------------------------------------------------

def test_agent_messages_unique_run_seq(con):
    _run(con)
    con.execute("INSERT INTO agent_messages (run_id, seq, role, content)"
                " VALUES ('r1', 0, 'user', 'halo')")
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO agent_messages (run_id, seq, role, content)"
                    " VALUES ('r1', 0, 'assistant', 'lagi')")


def test_agent_messages_tool_calls_harus_json_valid(con):
    _run(con)
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO agent_messages (run_id, seq, role, tool_calls)"
                    " VALUES ('r1', 0, 'assistant', '{bukan json')")
    con.execute("INSERT INTO agent_messages (run_id, seq, role, tool_calls)"
                " VALUES ('r1', 1, 'assistant', '[{\"id\":\"c1\"}]')")


def test_agent_messages_role_tool_wajib_tool_call_id(con):
    _run(con)
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO agent_messages (run_id, seq, role, content)"
                    " VALUES ('r1', 0, 'tool', 'hasil')")
    con.execute("INSERT INTO agent_messages (run_id, seq, role, content, tool_call_id)"
                " VALUES ('r1', 0, 'tool', 'hasil', 'call_1')")


def test_agent_messages_hanya_assistant_boleh_tool_calls(con):
    _run(con)
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO agent_messages (run_id, seq, role, content, tool_calls)"
                    " VALUES ('r1', 0, 'user', 'x', '[]')")


def test_agent_messages_wajib_content_atau_tool_calls(con):
    _run(con)
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO agent_messages (run_id, seq, role) VALUES ('r1', 0, 'assistant')")


def test_agent_messages_role_enum(con):
    _run(con)
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO agent_messages (run_id, seq, role, content)"
                    " VALUES ('r1', 0, 'developer', 'x')")


def test_agent_messages_cascade_pada_run(con):
    _run(con)
    con.execute("INSERT INTO agent_messages (run_id, seq, role, content)"
                " VALUES ('r1', 0, 'user', 'x')")
    con.execute("DELETE FROM worker_runs WHERE id = 'r1'")
    assert con.execute("SELECT COUNT(*) FROM agent_messages").fetchone()[0] == 0


# --- tool_invocations ---------------------------------------------------------

def _tool(c, seq=0, tool_name="list_areas", args="{}", target_host=None,
          in_scope=None, exit_code=None):
    con_ = c
    con_.execute(
        "INSERT INTO tool_invocations (run_id, seq, tool_name, args, target_host, in_scope, exit_code)"
        " VALUES ('r1', ?, ?, ?, ?, ?, ?)",
        (seq, tool_name, args, target_host, in_scope, exit_code))


def test_tool_invocations_out_of_scope_tidak_boleh_exit_code(con):
    _run(con)
    with pytest.raises(sqlite3.IntegrityError):
        _tool(con, tool_name="run_tool", target_host="evil.example", in_scope=0, exit_code=0)
    # in_scope=0 tanpa exit_code sah (bukti tool tidak dijalankan).
    _tool(con, tool_name="run_tool", target_host="evil.example", in_scope=0, exit_code=None)


def test_tool_run_tool_dan_http_request_wajib_target_host_dan_scope(con):
    _run(con)
    for name in ("run_tool", "http_request"):
        with pytest.raises(sqlite3.IntegrityError):  # tanpa target_host
            _tool(con, tool_name=name, in_scope=1)
        with pytest.raises(sqlite3.IntegrityError):  # tanpa in_scope
            _tool(con, tool_name=name, target_host="a.example")
    _tool(con, seq=1, tool_name="run_tool", target_host="a.example", in_scope=1, exit_code=0)


def test_tool_nama_enum_delapan_nilai(con):
    _run(con)
    allowed = ["run_tool", "http_request", "list_areas", "report_area",
               "report_finding", "request_gate", "heartbeat", "finish"]
    for seq, name in enumerate(allowed):
        host = "a.example" if name in ("run_tool", "http_request") else None
        scope = 1 if name in ("run_tool", "http_request") else None
        _tool(con, seq=seq, tool_name=name, target_host=host, in_scope=scope, exit_code=0)
    with pytest.raises(sqlite3.IntegrityError):
        _tool(con, seq=99, tool_name="curl_manual", target_host="a.example", in_scope=1)


def test_tool_args_harus_json_dan_unique_seq(con):
    _run(con)
    with pytest.raises(sqlite3.IntegrityError):
        _tool(con, tool_name="list_areas", args="{rusak")
    _tool(con, seq=1, tool_name="list_areas")
    with pytest.raises(sqlite3.IntegrityError):
        _tool(con, seq=1, tool_name="finish")


def test_tool_in_scope_enum(con):
    _run(con)
    with pytest.raises(sqlite3.IntegrityError):
        _tool(con, tool_name="run_tool", target_host="a.example", in_scope=2)


def test_worker_runs_agent_config_wajib_json_valid(con):
    _target(con)
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO worker_runs (id, target_id, role, status, agent_config)"
                    " VALUES ('r1', 't1', 'worker', 'running', '{rusak')")
    con.execute("INSERT INTO worker_runs (id, target_id, role, status, agent_config)"
                " VALUES ('r2', 't1', 'worker', 'running', '{\"mode\":\"worker\"}')")


def test_worker_runs_provider_fk_set_null(con):
    _provider(con)
    _run(con)
    con.execute("UPDATE worker_runs SET provider_id='p1', model_id='m' WHERE id='r1'")
    con.execute("DELETE FROM model_providers WHERE id='p1'")
    row = con.execute("SELECT provider_id, model_id FROM worker_runs WHERE id='r1'").fetchone()
    assert row == (None, "m"), "ON DELETE SET NULL: snapshot provider bisa hilang, model tetap"


# --- migrasi nyata ------------------------------------------------------------

@pytest.fixture()
def live_db(tmp_path, monkeypatch):
    conn_mod.DB_PATH = str(tmp_path / "control_n0.db")
    conn_mod._local.con = None
    yield tmp_path
    conn_mod._local.con = None


def test_migrate_idempoten_menambahkan_versi_3(live_db):
    fresh1 = migrate()
    fresh2 = migrate()
    assert 3 in fresh1
    assert fresh2 == [], "migrate kedua tidak menerapkan apa pun (idempoten)"
    versions = applied_versions()
    assert versions.count(3) == 1
    assert versions == sorted(set(versions))
    assert versions == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]


def test_migrasi_additive_mempertahankan_data_lama(live_db):
    """Data yang dibuat sebelum 003 (hanya 001 diterapkan) tetap utuh setelah migrasi."""
    con = conn_mod.get_conn()
    con.executescript((MIGRATIONS_DIR / "001_init.sql").read_text(encoding="utf-8"))
    con.execute(
        "INSERT INTO targets (id, program_name, platform, asset_type, primary_host, in_scope_hosts)"
        " VALUES ('lama', 'P', 'vdp', 'web', 'h.example', '[]')")
    con.execute("INSERT INTO worker_runs (id, target_id, role, status) VALUES ('old', 'lama', 'worker', 'running')")
    con.commit()

    fresh = migrate()
    assert fresh == [2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15], "migrasi baru diterapkan di atas data lama"

    con = conn_mod.get_conn()
    row = con.execute("SELECT provider_id, model_id, agent_config FROM worker_runs WHERE id='old'").fetchone()
    assert row["provider_id"] is None and row["model_id"] is None and row["agent_config"] is None
    assert con.execute("SELECT COUNT(*) AS n FROM targets WHERE id='lama'").fetchone()["n"] == 1
    assert con.execute("SELECT COUNT(*) AS n FROM worker_runs WHERE id='old'").fetchone()["n"] == 1


def test_file_migrasi_003_ada_dan_dinamai_benar():
    assert MIGRATION.exists(), "003_agent_runtime.sql wajib ada (aturan keras #7)"
    assert MIGRATION.name.startswith("003_")
