"""Tes N17: prompt discovery khusus (universal + injeksi kategori).

Cover: migrasi 008 idempoten + seed universal + unique index kategori;
render_discovery_prompt (universal/fallback/guard ValueError);
llm_suggest_candidates (mock provider: source=llm-triage, filter scope,
dedup, invarian targets; role triage kosong -> skipped); router discover
(jalur feed + llm.skipped) + GET/POST /api/discovery/prompts.
"""

from __future__ import annotations

import json
import sqlite3

import httpx
import pytest
from fastapi.testclient import TestClient

import controlplane.db.conn as conn_mod
import controlplane.orchestrator.discovery as disc
import controlplane.orchestrator.discovery_prompts as dp
from controlplane.api import auth
from controlplane.db import migrate as migrate_mod
from controlplane.db.seed import seed_switches
from controlplane.orchestrator.discovery import (
    _parse_llm_candidates,
    llm_suggest_candidates,
)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """DB fresh + seed; MockTransport transport seam untuk AgentClient."""
    db_path = tmp_path / "control_n17.db"
    secrets_dir = tmp_path / "secrets"
    monkeypatch.setattr(conn_mod, "DB_PATH", str(db_path))
    monkeypatch.setenv("CP_SECRETS_DIR", str(secrets_dir))
    conn_mod._local.con = None
    migrate_mod.migrate()
    seed_switches()
    from controlplane.api.main import create_app as _ca
    client = TestClient(_ca())
    return {"client": client, "tmp": tmp_path, "db_path": db_path,
            "con": conn_mod.get_conn()}


# --- migrasi 008 ----------------------------------------------------------------

def test_migrasi_008_idempoten_seed_universal(env):
    con = env["con"]
    row = con.execute(
        "SELECT id, category, is_universal FROM discovery_prompts"
        " WHERE is_universal = 1").fetchone()
    assert row is not None
    assert row["category"] is None
    from controlplane.db import migrate as m
    m.migrate()
    count = con.execute("SELECT COUNT(*) FROM discovery_prompts").fetchone()[0]
    assert count == 1
    idx = con.execute(
        "SELECT name FROM sqlite_master WHERE type='index'"
        " AND name='idx_discovery_prompts_category'").fetchone()
    assert idx is not None


def test_unique_index_kategori_dupe_ditolak(env):
    con = env["con"]
    now = "2026-01-01T00:00:00Z"
    con.execute(
        "INSERT INTO discovery_prompts (id, category, template, is_universal,"
        " created_at, updated_at) VALUES ('cat-a', 'api', 'T {platform}', 0, ?, ?)",
        (now, now))
    con.commit()
    with pytest.raises(sqlite3.IntegrityError):
        con.execute(
            "INSERT INTO discovery_prompts (id, category, template, is_universal,"
            " created_at, updated_at) VALUES ('cat-a2', 'api', 'T2', 0, ?, ?)",
            (now, now))
    con.rollback()


# --- render_discovery_prompt ------------------------------------------------------

def test_render_universal_tanpa_kategori(env):
    con = env["con"]
    out = dp.render_discovery_prompt(con, "bugcrowd", None)
    assert out is not None
    assert "bugcrowd" in out
    assert dp.NO_HINTS in out
    assert "{platform}" not in out and "{hints}" not in out


def test_render_dengan_kategori_terdaftar(env):
    con = env["con"]
    now = "2026-01-01T00:00:00Z"
    con.execute(
        "INSERT INTO discovery_prompts (id, category, template, is_universal,"
        " created_at, updated_at) VALUES ('cat-api', 'api', '- Fokus API', 0, ?, ?)",
        (now, now))
    out = dp.render_discovery_prompt(con, "independent", "api")
    assert out is not None
    assert "- Fokus API" in out
    assert dp.NO_HINTS not in out


def test_render_kategori_tak_dikenal_fallback_universal(env):
    con = env["con"]
    out = dp.render_discovery_prompt(con, "bugcrowd", "kategori-aneh")
    assert out is not None
    assert dp.NO_HINTS in out


def test_render_tanpa_template_universal_none(env, monkeypatch):
    con = env["con"]
    con.execute("DELETE FROM discovery_prompts")
    con.commit()
    assert dp.render_discovery_prompt(con, "bugcrowd", None) is None


def test_render_placeholder_tersisa_valueerror(env, monkeypatch):
    con = env["con"]
    monkeypatch.setattr(
        dp, "get_universal_template", lambda con: "Prompt {platform} {tidak_kenal}")
    with pytest.raises(ValueError):
        dp.render_discovery_prompt(con, "bugcrowd", None)


# --- parse kandidat LLM -----------------------------------------------------------

def test_parse_blok_json_valid():
    payload = [{"slug": "acme", "name": "Acme", "primary_host": "acme.com",
                "in_scope_hosts": ["*.acme.com", "acme.com"], "reason": "r"}]
    content = 'teks ```json\n' + json.dumps(payload) + '\n``` selesai'
    items, invalid = _parse_llm_candidates(content)
    assert len(items) == 1 and invalid == 0
    assert items[0]["primary_host"] == "acme.com"


def test_parse_invalid_dan_limit():
    items, invalid = _parse_llm_candidates(
        '```json\n[{"slug": "x", "primary_host": "x.com", "in_scope_hosts": ["x.com"]},'
        ' {"slug": ""}, "bukan-dict"]\n```', limit=5)
    assert len(items) == 1
    assert invalid == 2


# --- llm_suggest_candidates -------------------------------------------------------

def _setup_triage_provider(env, monkeypatch):
    """Provider + model + role triage + discovery_runs row (FK last_run_id)."""
    con = env["con"]
    pid, mid = "prov-triage", "kimi-test"
    con.execute(
        "INSERT INTO model_providers (id, name, base_url, api_key_ref, api_mode)"
        " VALUES (?, ?, ?, ?, ?)",
        (pid, "Triage", "http://mock", "triage-key.txt", "chat_completions"))
    con.execute(
        "INSERT INTO model_catalog (provider_id, model_id) VALUES (?, ?)",
        (pid, mid))
    con.execute(
        "INSERT INTO role_settings (role, provider_id, model_id, temperature,"
        " max_steps) VALUES ('triage', ?, ?, 0.2, 40)", (pid, mid))
    con.commit()
    key_path = env["tmp"] / "secrets" / "triage-key.txt"
    key_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.write_text("sk-triage-test", encoding="utf-8")
    con.execute("UPDATE model_providers SET api_key_ref = ? WHERE id = ?",
                (str(key_path), pid))
    con.commit()
    return pid, mid


def _mock_llm_transport(handler):
    return httpx.MockTransport(handler)


def test_llm_suggest_kandidat_valid_masuk_candidate_targets(env, monkeypatch):
    con = env["con"]
    _setup_triage_provider(env, monkeypatch)
    payload = [{"slug": "acme", "name": "Acme Corp",
                "primary_host": "acme.com",
                "in_scope_hosts": ["*.acme.com", "acme.com"], "reason": "ok"}]
    body = json.dumps({"choices": [{"message": {"content":
        "```json\n" + json.dumps(payload) + "\n```"}}]})
    transport = _mock_llm_transport(
        lambda req: httpx.Response(200, request=req, json=json.loads(body)))
    monkeypatch.setattr(disc, "set_agent_transport_factory",
                        lambda f: None, raising=False)
    monkeypatch.setattr(disc, "_agent_transport_factory",
                        lambda: transport, raising=False)
    _make_run_row(env, "run-t17a")
    out = llm_suggest_candidates(con, "run-t17a", "bugcrowd", None,
                                 "prov-triage", "kimi-test")
    assert out["added"] == 1 and out["skipped"] is None
    row = con.execute(
        "SELECT * FROM candidate_targets WHERE id='acme'").fetchone()
    assert row is not None
    assert row["source"] == "llm-triage"
    assert row["probe_state"] == "unprobed"
    hosts = json.loads(row["in_scope_hosts"])
    assert "acme.com" in hosts
    assert con.execute("SELECT COUNT(*) FROM targets").fetchone()[0] == 0


def test_llm_kandidat_diluar_scope_dibuang_dengan_event(env, monkeypatch):
    con = env["con"]
    _setup_triage_provider(env, monkeypatch)
    payload = [{"slug": "evil", "name": "Evil",
                "primary_host": "bugcrowd.com",
                "in_scope_hosts": ["bugcrowd.com"], "reason": "x"}]
    transport = _mock_llm_transport(
        lambda req: httpx.Response(200, request=req, json={"choices": [
            {"message": {"content": "```json\n" + json.dumps(payload) + "\n```"}}]}))
    monkeypatch.setattr(disc, "_agent_transport_factory",
                        lambda: transport, raising=False)
    out = _make_run_row(env, "run-t17b")
    out = llm_suggest_candidates(con, "run-t17b", "bugcrowd", None,
                                 "prov-triage", "kimi-test")
    assert out["added"] == 0
    assert out["rejected_scope"] >= 1
    ev = con.execute(
        "SELECT COUNT(*) FROM pipeline_events WHERE event_type='scope.violation'"
    ).fetchone()[0]
    assert ev >= 1
    assert con.execute(
        "SELECT COUNT(*) FROM candidate_targets WHERE id='evil'").fetchone()[0] == 0


def test_llm_dedup_tidak_dobel(env, monkeypatch):
    con = env["con"]
    _setup_triage_provider(env, monkeypatch)
    payload = [{"slug": "acme", "name": "Acme", "primary_host": "acme.com",
                "in_scope_hosts": ["acme.com"], "reason": "x"}]
    transport = _mock_llm_transport(
        lambda req: httpx.Response(200, request=req, json={"choices": [
            {"message": {"content": "```json\n" + json.dumps(payload) + "\n```"}}]}))
    monkeypatch.setattr(disc, "_agent_transport_factory",
                        lambda: transport, raising=False)
    _make_run_row(env, "run-t17c1")
    llm_suggest_candidates(con, "run-t17c1", "bugcrowd", None,
                           "prov-triage", "kimi-test")
    _make_run_row(env, "run-t17c2")
    out2 = llm_suggest_candidates(con, "run-t17c2", "bugcrowd", None,
                                  "prov-triage", "kimi-test")
    assert out2["added"] == 0
    assert con.execute(
        "SELECT COUNT(*) FROM candidate_targets WHERE id='acme'").fetchone()[0] == 1


def test_role_triage_tidak_diset_skipped_tanpa_insert(env):
    con = env["con"]
    out = llm_suggest_candidates(con, "run-t17d", "bugcrowd", None, "", "")
    assert out["skipped"] == "role_triage_not_set"
    assert con.execute("SELECT COUNT(*) FROM candidate_targets").fetchone()[0] == 0


def test_llm_provider_error_tidak_lempar(env, monkeypatch):
    con = env["con"]
    _setup_triage_provider(env, monkeypatch)
    monkeypatch.setattr(disc, "_agent_transport_factory",
                        lambda: httpx.MockTransport(
                            lambda req: (_ for _ in ()).throw(httpx.ConnectError("x"))),
                        raising=False)
    out = llm_suggest_candidates(con, "run-t17e", "bugcrowd", None,
                                 "prov-triage", "kimi-test")
    # client.chat membungkus httpx.ConnectError jadi ProviderTimeout
    assert out["skipped"].startswith(("provider_error:ProviderTimeout",
                                      "provider_error:ConnectError",
                                      "provider_error:HTTPError"))


# --- router ----------------------------------------------------------------------

def test_discover_tanpa_provider_jalur_feed_llm_skipped(env, monkeypatch):
    monkeypatch.setattr(
        disc, "ingest",
        lambda con, min_bounty, platform="bugcrowd": (0, []))
    monkeypatch.setattr(
        disc, "triage",
        lambda con, run_id, limit: {"counts": {"probed": 0}, "skipped": []})
    r = env["client"].post("/api/targets/discover", json={},
                           headers={"Authorization": f"Bearer {_tok(env)}"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["llm"]["skipped"] == "role_triage_not_set"


def test_discovery_prompts_get_post(env):
    token = _tok(env)
    r = env["client"].get("/api/discovery/prompts",
                          headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    items = r.json()
    assert any(i["is_universal"] for i in items["items"])
    r2 = env["client"].post("/api/discovery/prompts", json={
        "category": "web", "template": "- {platform} cek web"},
        headers={"Authorization": f"Bearer {token}"})
    assert r2.status_code == 200, r2.text
    r3 = env["client"].get("/api/discovery/prompts",
                           headers={"Authorization": f"Bearer {token}"})
    cats = r3.json()["categories"]
    assert "web" in cats
    r4 = env["client"].post("/api/discovery/prompts", json={
        "category": "web2", "template": "pakai {salah_placeholder}"},
        headers={"Authorization": f"Bearer {token}"})
    assert r4.status_code == 422
    assert r4.json()["error"]["code"] == "unknown_placeholder"


def test_discovery_prompts_tanpa_token_401(env):
    assert env["client"].get("/api/discovery/prompts").status_code == 401


# --- helper ----------------------------------------------------------------------

def _tok(env) -> str:
    token, _row = auth.create_token(name="op-n17", role="operator")
    return token


def _make_run_row(env, run_id: str) -> None:
    """Buat row discovery_runs dulu (FK last_run_id candidate_targets)."""
    con = env["con"]
    con.execute(
        "INSERT INTO discovery_runs (id, started_at) VALUES (?, ?)",
        (run_id, "2026-01-01T00:00:00Z"))
    con.commit()


def test_invarian_targets_tak_disentuh_llm(env, monkeypatch):
    con = env["con"]
    _setup_triage_provider(env, monkeypatch)
    before = con.execute("SELECT COUNT(*) FROM targets").fetchone()[0]
    payload = [{"slug": "acme", "name": "Acme", "primary_host": "acme.com",
                "in_scope_hosts": ["acme.com"], "reason": "x"}]
    transport = _mock_llm_transport(
        lambda req: httpx.Response(200, request=req, json={"choices": [
            {"message": {"content": "```json\n" + json.dumps(payload) + "\n```"}}]}))
    monkeypatch.setattr(disc, "_agent_transport_factory",
                        lambda: transport, raising=False)
    _make_run_row(env, "run-t17f")
    llm_suggest_candidates(con, "run-t17f", "bugcrowd", None,
                           "prov-triage", "kimi-test")
    after = con.execute("SELECT COUNT(*) FROM targets").fetchone()[0]
    assert before == after


def test_llm_ingest_setelah_update_tanpa_commit_tidak_500(env, monkeypatch):
    """N41b regresi insiden produksi 2026-12-02 19:13.

    triage() mengakhiri dengan UPDATE (transaksi implisit sqlite3 terbuka).
    Bila pemanggil lupa commit lalu _ingest_llm_candidates memanggil
    BEGIN IMMEDIATE -> 'cannot start a transaction within a transaction'.
    Guard `con.in_transaction` wajib meluluhkan transaksi implisit itu.
    """
    con = env["con"]
    _setup_triage_provider(env, monkeypatch)
    payload = [{"slug": "acme", "name": "Acme", "primary_host": "acme.com",
                "in_scope_hosts": ["acme.com"], "reason": "x"}]
    transport = _mock_llm_transport(
        lambda req: httpx.Response(200, request=req, json={"choices": [
            {"message": {"content": "```json\n" + json.dumps(payload) + "\n```"}}]}))
    monkeypatch.setattr(disc, "_agent_transport_factory",
                        lambda: transport, raising=False)
    _make_run_row(env, "run-t17g")
    # Simulasi pemanggil yang meninggalkan transaksi implisit terbuka
    # (persis state akhir triage() pra-N41b).
    con.execute("UPDATE discovery_prompts SET updated_at='2026-01-01T00:00:00Z'"
                " WHERE is_universal = 1")
    assert con.in_transaction
    out = llm_suggest_candidates(con, "run-t17g", "bugcrowd", None,
                                 "prov-triage", "kimi-test")
    assert out["added"] == 1 and out["skipped"] is None
    row = con.execute(
        "SELECT state FROM candidate_targets WHERE id='acme'").fetchone()
    assert row is not None and row["state"] == "new"


def test_llm_wildcard_pola_scope_tidak_ditolak_sebagai_host(env, monkeypatch):
    """N41c regresi insiden live 2026-12-02 19:36.

    LLM mengusulkan pola wildcard ('*.shopify.com') di in_scope_hosts.
    normalize_host menolak '*' -> event scope.violation palsu 'host tidak
    sah'. Pola wajib lewat target_hosts (wildcard dipertahankan), host
    konkret tetap normalize_host; primary apex tetap in-scope via pelengkap.
    """
    con = env["con"]
    _setup_triage_provider(env, monkeypatch)
    payload = [{"slug": "shopify", "name": "Shopify",
                "primary_host": "shopify.com",
                "in_scope_hosts": ["*.shopify.com", "shopify.com",
                                   "*.myshopify.com"], "reason": "x"}]
    transport = _mock_llm_transport(
        lambda req: httpx.Response(200, request=req, json={"choices": [
            {"message": {"content": "```json\n" + json.dumps(payload) + "\n```"}}]}))
    monkeypatch.setattr(disc, "_agent_transport_factory",
                        lambda: transport, raising=False)
    _make_run_row(env, "run-t17h")
    out = llm_suggest_candidates(con, "run-t17h", "bugcrowd", None,
                                 "prov-triage", "kimi-test")
    assert out["added"] == 1 and out["skipped"] is None
    assert out["rejected_scope"] == 0
    row = con.execute(
        "SELECT primary_host, in_scope_hosts FROM candidate_targets"
        " WHERE id='shopify'").fetchone()
    assert row["primary_host"] == "shopify.com"
    hosts = json.loads(row["in_scope_hosts"])
    assert "*.shopify.com" in hosts and "shopify.com" in hosts
    ev = con.execute(
        "SELECT COUNT(*) FROM pipeline_events WHERE"
        " event_type='scope.violation'").fetchone()[0]
    assert ev == 0


def test_llm_pola_scope_berbahaya_dibuang_host_konkret_dipertahankan(
        env, monkeypatch):
    """Pola tak sah (javascript:) dibuang target_hosts; primary yang valid
    tetap lolos — gate gagal-tertutup tetap terjaga."""
    con = env["con"]
    _setup_triage_provider(env, monkeypatch)
    payload = [{"slug": "acme", "name": "Acme", "primary_host": "acme.com",
                "in_scope_hosts": ["javascript:alert(1)", "*.acme.com"],
                "reason": "x"}]
    transport = _mock_llm_transport(
        lambda req: httpx.Response(200, request=req, json={"choices": [
            {"message": {"content": "```json\n" + json.dumps(payload) + "\n```"}}]}))
    monkeypatch.setattr(disc, "_agent_transport_factory",
                        lambda: transport, raising=False)
    _make_run_row(env, "run-t17i")
    out = llm_suggest_candidates(con, "run-t17i", "bugcrowd", None,
                                 "prov-triage", "kimi-test")
    assert out["added"] == 1 and out["rejected_scope"] == 0
    row = con.execute(
        "SELECT in_scope_hosts FROM candidate_targets WHERE id='acme'"
    ).fetchone()
    hosts = json.loads(row["in_scope_hosts"])
    assert "javascript:alert(1)" not in hosts
    assert "*.acme.com" in hosts and "acme.com" in hosts


def test_llm_primary_luar_pola_ditolak(env, monkeypatch):
    """primary_host di luar pola scope tetap dibuang (gagal-tertutup)."""
    con = env["con"]
    _setup_triage_provider(env, monkeypatch)
    payload = [{"slug": "outsider", "name": "Out",
                "primary_host": "evil.example.net",
                "in_scope_hosts": ["*.shopify.com"], "reason": "x"}]
    transport = _mock_llm_transport(
        lambda req: httpx.Response(200, request=req, json={"choices": [
            {"message": {"content": "```json\n" + json.dumps(payload) + "\n```"}}]}))
    monkeypatch.setattr(disc, "_agent_transport_factory",
                        lambda: transport, raising=False)
    _make_run_row(env, "run-t17j")
    out = llm_suggest_candidates(con, "run-t17j", "bugcrowd", None,
                                 "prov-triage", "kimi-test")
    assert out["added"] == 0
    assert con.execute(
        "SELECT COUNT(*) FROM candidate_targets WHERE id='outsider'"
    ).fetchone()[0] == 0


def test_llm_policy_url_dari_reason_tersimpan(env, monkeypatch):
    """N41d regresi insiden 502 import 2026-12-02 20:5x.

    Kandidat LLM tanpa scope_url feed: import mem-fallback ke halaman
    engagement Bugcrowd (404 utk kandidat non-Bugcrowd). URL policy yang
    prompt WAJIBkan di reason ('peraturan: <URL>') wajib tersimpan di
    policy_url dan dipakai fetch_intel.
    """
    con = env["con"]
    _setup_triage_provider(env, monkeypatch)
    reason = ("peraturan: https://www.hackerone.com/policy "
              "| scope: *.hackerone.com | larangan: brute force")
    payload = [{"slug": "h1policy", "name": "H1 Policy",
                "primary_host": "hackerone.com",
                "in_scope_hosts": ["*.hackerone.com", "hackerone.com"],
                "reason": reason}]
    transport = _mock_llm_transport(
        lambda req: httpx.Response(200, request=req, json={"choices": [
            {"message": {"content": "```json\n" + json.dumps(payload) + "\n```"}}]}))
    monkeypatch.setattr(disc, "_agent_transport_factory",
                        lambda: transport, raising=False)
    _make_run_row(env, "run-t17k")
    out = llm_suggest_candidates(con, "run-t17k", "bugcrowd", None,
                                 "prov-triage", "kimi-test")
    assert out["added"] == 1
    row = con.execute(
        "SELECT policy_url, scope_url FROM candidate_targets"
        " WHERE id='h1policy'").fetchone()
    assert row["policy_url"] == "https://www.hackerone.com/policy"
    assert row["scope_url"] is None


def test_llm_policy_url_kosong_bila_reason_tanpa_url(env, monkeypatch):
    con = env["con"]
    _setup_triage_provider(env, monkeypatch)
    payload = [{"slug": "nourl", "name": "NoUrl",
                "primary_host": "example.com",
                "in_scope_hosts": ["example.com"],
                "reason": "tanpa url policy"}]
    transport = _mock_llm_transport(
        lambda req: httpx.Response(200, request=req, json={"choices": [
            {"message": {"content": "```json\n" + json.dumps(payload) + "\n```"}}]}))
    monkeypatch.setattr(disc, "_agent_transport_factory",
                        lambda: transport, raising=False)
    _make_run_row(env, "run-t17l")
    out = llm_suggest_candidates(con, "run-t17l", "bugcrowd", None,
                                 "prov-triage", "kimi-test")
    assert out["added"] == 1
    row = con.execute(
        "SELECT policy_url FROM candidate_targets WHERE id='nourl'").fetchone()
    assert row["policy_url"] is None


def test_intel_url_for_kandidat_llm():
    """Fallback URL policy kandidat LLM: policy_url > primary_host."""
    assert disc.intel_url_for({"scope_url": "https://a.com/x", "source": "x"},
                              "slug") == "https://a.com/x"
    assert disc.intel_url_for(
        {"source": "llm-triage", "primary_host": "example.com",
         "policy_url": "https://example.com/policy"}, "slug") == \
        "https://example.com/policy"
    assert disc.intel_url_for(
        {"source": "llm-triage", "primary_host": "example.com",
         "policy_url": None}, "slug") == "https://example.com"
    assert disc.intel_url_for(
        {"source": "bugcrowd", "primary_host": "example.com"}, "slug") == \
        "https://bugcrowd.com/engagements/slug"
