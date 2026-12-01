"""Discovery kandidat (migrasi 006): ingest, triage, intel TTL, ranking,
import â€” offline penuh via httpx.MockTransport + DB SQLite fresh per tes.
"""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient

import controlplane.db.conn as conn_mod
import controlplane.orchestrator.discovery as disc
from controlplane.api import auth
from controlplane.db import migrate as migrate_mod
from controlplane.db.conn import get_conn, now_utc
from controlplane.db.seed import seed_switches


@pytest.fixture()
def fresh(tmp_path, monkeypatch):
    path = tmp_path / "control_m11.db"
    monkeypatch.setattr(conn_mod, "DB_PATH", str(path))
    conn_mod._local.con = None
    migrate_mod.migrate()
    seed_switches()
    return path


@pytest.fixture()
def client(fresh):
    from controlplane.api.main import create_app
    return TestClient(create_app())


_token_seq = 0


def _token(role):
    global _token_seq
    _token_seq += 1
    raw, _ = auth.create_token(f"{role}-{_token_seq}", role)
    return {"Authorization": f"Bearer {raw}"}


def _operator():
    return _token("operator")


def _viewer():
    return _token("viewer")


# --- helper: feed mock ---------------------------------------------------------

BI = [
    {"name": "Alpha", "slug": "engagements/alpha", "maxBounty": 1000,
     "submissionState": "open", "firstSeenAt": "2026-11-01T00:00:00Z",
     "url": "https://bugcrowd.com/engagements/alpha"},
    {"name": "Beta", "slug": "engagements/beta-mbb-og", "maxBounty": 2000,
     "submissionState": "open",
     "url": "https://bugcrowd.com/engagements/beta-mbb-og"},
    {"name": "Closed", "slug": "engagements/closed", "maxBounty": 900,
     "submissionState": "closed",
     "url": "https://bugcrowd.com/engagements/closed"},
    {"name": "Cheap", "slug": "engagements/cheap", "maxBounty": 10,
     "url": "https://bugcrowd.com/engagements/cheap"},
]
BTD = [
    {"name": "Alpha", "max_payout": 1500, "safe_harbor": True,
     "url": "https://bugcrowd.com/engagements/alpha",
     "targets": {"in_scope": [
         {"uri": "*.alpha.com", "type": "website", "name": "Alpha web"},
         {"uri": "api.alpha.com", "type": "api", "name": "Alpha API"},
         {"uri": "apps.apple.com/app/alpha", "type": "ios", "name": "app"},
     ]}},
    {"name": "Beta Group", "max_payout": 2500,
     "url": "https://bugcrowd.com/engagements/beta-mbb-og",
     "targets": {"in_scope": [
         {"uri": "*.beta.example", "type": "website", "name": "beta"},
     ]}},
]


def _mock_factory(handler):
    transport = httpx.MockTransport(handler)

    def factory():
        return httpx.Client(transport=transport)

    return factory


def _handler_all_live(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    if "bountyindex" in url:
        return httpx.Response(200, json=BI)
    if "bounty-targets-data" in url:
        return httpx.Response(200, json=BTD)
    if "/engagements/" in url:
        slug = url.rstrip("/").rsplit("/", 1)[-1]
        if slug == "closed-slug":
            return httpx.Response(404)
        return httpx.Response(200, text='{"rewardedVulnerabilities": 3,'
                                        ' "averagePayout": 400.5}')
    return httpx.Response(500)


@pytest.fixture()
def live_mock():
    disc.set_http_factory(_mock_factory(_handler_all_live))
    yield
    disc.set_http_factory(None)


# --- ingest ---------------------------------------------------------------------

def test_ingest_dedupe_suffix_kanonik(fresh, live_mock):
    con = get_conn()
    added, sources = disc.ingest(con)
    assert added == 2  # alpha + beta; closed (state) & cheap (payout) ditolak
    assert set(sources) == {"bountyindex", "bounty-targets-data"}
    rows = {r["id"]: dict(r) for r in
            con.execute("SELECT * FROM candidate_targets").fetchall()}
    assert set(rows) == {"alpha", "beta-mbb-og"}
    assert rows["alpha"]["state"] == "new"
    assert rows["alpha"]["max_payout"] == 1500.0  # btd menimpa bountyindex
    hosts = json.loads(rows["alpha"]["in_scope_hosts"])
    # `*.alpha.com` dari feed dipertahankan sebagai wildcard (subdomain sah
    # seperti www.alpha.com harus in-scope agar worker tidak berhenti exit 20).
    assert "*.alpha.com" in hosts
    assert "api.alpha.com" in hosts


def test_ingest_dua_kali_tidak_duplikat(fresh, live_mock):
    con = get_conn()
    disc.ingest(con)
    added2, _ = disc.ingest(con)
    assert added2 == 0


def test_ingest_semua_sumber_mati_raise(fresh, monkeypatch):
    def handler(request):
        return httpx.Response(503)
    disc.set_http_factory(_mock_factory(handler))
    try:
        with pytest.raises(disc.DiscoveryUnavailable):
            disc.ingest(get_conn())
    finally:
        disc.set_http_factory(None)


def test_ingest_kandidat_di_targets_dilarang_masuk_lagi(fresh, live_mock):
    con = get_conn()
    con.execute(
        "INSERT INTO targets (id, program_name, platform, asset_type,"
        " primary_host, in_scope_hosts) VALUES ('alpha', 'A', 'bugcrowd',"
        " 'web', 'alpha.com', '[\"*.alpha.com\"]')")
    con.execute(
        "INSERT INTO targets (id, program_name, platform, asset_type,"
        " primary_host, in_scope_hosts) VALUES ('beta-mbb-og', 'B', 'bugcrowd',"
        " 'web', 'beta.example', '[\"*.beta.example\"]')")
    con.commit()
    added, _ = disc.ingest(con)
    assert added == 0  # keduanya sudah jadi target -> dilarang masuk kandidat
    rows = con.execute("SELECT COUNT(*) FROM candidate_targets").fetchone()[0]
    assert rows == 0


def test_ingest_alias_target_lewat_slug_key(fresh, live_mock):
    con = get_conn()
    con.execute(
        "INSERT INTO targets (id, program_name, platform, asset_type,"
        " primary_host, in_scope_hosts) VALUES ('beta', 'B', 'bugcrowd',"
        " 'web', 'beta.example', '[\"*.beta.example\"]')")
    con.commit()
    added, _ = disc.ingest(con)
    ids = {r["id"] for r in
           con.execute("SELECT id FROM candidate_targets").fetchall()}
    assert added == 1
    assert ids == {"alpha"}  # beta-mbb-og dedupe ke target 'beta' via slug_key


# --- slug kanonik ----------------------------------------------------------------

def test_slug_key_buang_suffix():
    assert disc.slug_key("beta-mbb-og") == disc.slug_key("beta")
    assert disc.slug_key("aiven") == disc.slug_key("aiven-vdp-pro")
    assert disc.slug_key("opensea") == "opensea"


# --- triage ------------------------------------------------------------------------

def _probe_setup(con):
    """Kandidat langsung state='candidate' tanpa lewat feed."""
    now = now_utc()
    con.executemany(
        "INSERT INTO candidate_targets (id, platform, name, in_scope_hosts,"
        " state, created_at, updated_at) VALUES (?, 'bugcrowd', ?, ?, 'candidate', ?, ?)",
        [
            ("good", "Good", '["good.example"]', now, now),
            ("dead", "Dead", '["dead.example"]', now, now),
            ("huge", "Huge", '["huge.example"]', now, now),
            ("opaque", "Opaque", '["marketplace.atlassian.com"]', now, now),
            ("blank", "Blank", None, now, now),
        ])
    con.commit()


def _handler_triage(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    slug = url.rstrip("/").rsplit("/", 1)[-1]
    if slug == "statistics":
        slug = url.rstrip("/").rsplit("/", 2)[-2]
    if slug == "dead":
        return httpx.Response(404)
    if slug == "huge":
        return httpx.Response(200, json={"rewardedVulnerabilities": 900})
    if slug == "blank":
        return httpx.Response(200, text="<html>no stats</html>")
    return httpx.Response(200, json={"rewardedVulnerabilities": 5,
                                     "averagePayout": "$300.00"})


def test_triage_keputusan_per_gate(fresh):
    con = get_conn()
    _probe_setup(con)
    run_id = disc.start_run(con)
    disc.set_http_factory(_mock_factory(_handler_triage))
    try:
        summary = disc.triage(con, run_id)
    finally:
        disc.set_http_factory(None)
    rows = {r["id"]: dict(r) for r in
            con.execute("SELECT * FROM candidate_targets").fetchall()}
    assert rows["good"]["state"] == "candidate"
    assert rows["good"]["probe_state"] == "probed"
    assert rows["good"]["rewarded_vulns"] == 5
    assert rows["dead"]["state"] == "rejected"
    assert rows["huge"]["state"] == "rejected"  # jenuh
    assert rows["opaque"]["state"] == "rejected"  # semua host store/blocked
    # blank: halaman 200 tanpa stats -> probe_failed, TETAP eligible
    assert rows["blank"]["state"] == "candidate"
    assert rows["blank"]["probe_state"] == "probe_failed"
    assert summary["counts"]["probed"] == 1
    assert summary["counts"]["failed"] == 1
    assert summary["counts"]["saturated"] == 1
    assert summary["counts"]["dead"] == 1
    assert summary["counts"]["opaque"] == 1
    skipped_gates = {s["gate"] for s in summary["skipped"]}
    assert skipped_gates == {"dead_slug", "saturated", "blocked_host"}


def test_triage_probe_failed_tetap_masuk_pool(fresh):
    con = get_conn()
    _probe_setup(con)
    run_id = disc.start_run(con)
    disc.set_http_factory(_mock_factory(_handler_triage))
    try:
        disc.triage(con, run_id)
    finally:
        disc.set_http_factory(None)
    pool = disc.rank_pool(con)
    ids = [c["id"] for c in pool]
    assert "blank" in ids  # probe_failed eligible
    assert "good" in ids


def test_ranking_unprobed_tak_ada_di_pool(fresh):
    con = get_conn()
    _probe_setup(con)
    pool_ids = {c["id"] for c in disc.rank_pool(con)}
    assert pool_ids == set()  # semua masih probe_state='unprobed'


# --- ranking tiered -----------------------------------------------------------------

def _rank_setup(con):
    rows = [
        # id, probe_state, intel_state, payout, age, hosts
        ("r-good-probed", "probed", "none", 1000.0, 10, '["a.example"]'),
        ("r-probe-failed", "probe_failed", "none", 1000.0, 10, '["b.example"]'),
        ("r-fresh-intel", "probed", "fresh", 500.0, 40, '["c.example"]'),
        ("r-no-data", "probed", "none", 0.0, None, '["d.example"]'),
        ("r-unprobed", "unprobed", "none", 5000.0, 1, '["e.example"]'),
    ]
    for cid, probe, intel, payout, age, hosts in rows:
        con.execute(
            "INSERT INTO candidate_targets (id, platform, in_scope_hosts,"
            " probe_state, intel_state, max_payout, age_days, state)"
            " VALUES (?, 'bugcrowd', ?, ?, ?, ?, ?, 'candidate')",
            (cid, hosts, probe, intel, payout, age))
    con.commit()


def test_ranking_tier_intel_lalu_probe_lalu_data(fresh):
    con = get_conn()
    _rank_setup(con)
    ids = [c["id"] for c in disc.rank_pool(con)]
    assert ids[0] == "r-fresh-intel"        # intel fresh tier paling atas
    assert "r-unprobed" not in ids          # unprobed DILARANG pool
    # probed (data lengkap) sebelum probe_failed
    assert ids.index("r-good-probed") < ids.index("r-probe-failed")
    # no-data (kompleteness 1) kalah dari good (kompleteness 3)
    assert ids.index("r-good-probed") < ids.index("r-no-data")


def test_ranking_age_none_tidak_kalah_komplet(fresh):
    con = get_conn()
    con.execute(
        "INSERT INTO candidate_targets (id, platform, in_scope_hosts,"
        " probe_state, intel_state, max_payout, age_days, state)"
        " VALUES ('x-full', 'bugcrowd', '[\"x.example\"]', 'probed',"
        " 'none', 900.0, 5, 'candidate')")
    con.execute(
        "INSERT INTO candidate_targets (id, platform, in_scope_hosts,"
        " probe_state, intel_state, max_payout, age_days, state)"
        " VALUES ('x-noage', 'bugcrowd', '[\"y.example\"]', 'probed',"
        " 'none', 900.0, NULL, 'candidate')")
    con.commit()
    ids = [c["id"] for c in disc.rank_pool(con)]
    # sama-sama probed, payout sama: yang age-nya ada menang (kompleteness)
    assert ids.index("x-full") < ids.index("x-noage")


# --- intel + TTL ---------------------------------------------------------------------

def test_intel_stale_detection():
    assert disc.intel_stale({}) is True
    assert disc.intel_stale({"intel_policy_md": "x"}) is True  # tanpa expiry
    past = "2020-01-01T00:00:00Z"
    future = "2099-01-01T00:00:00Z"
    assert disc.intel_stale({"intel_policy_md": "x",
                             "intel_expires_at": past}) is True
    assert disc.intel_stale({"intel_policy_md": "x",
                             "intel_expires_at": future}) is False


def test_fetch_intel_menyimpan_md_dan_ttl_7_hari(fresh):
    con = get_conn()
    now = now_utc()
    con.execute(
        "INSERT INTO candidate_targets (id, platform, in_scope_hosts,"
        " probe_state, intel_state, state, created_at, updated_at)"
        " VALUES ('policy', 'bugcrowd', '[\"p.example\"]', 'probed',"
        " 'none', 'candidate', ?, ?)", (now, now))
    con.commit()
    disc.set_http_factory(_mock_factory(
        lambda request: httpx.Response(200, text="# Rules\nNo automated scanning.")))
    try:
        result = disc.fetch_intel(con, "policy")
    finally:
        disc.set_http_factory(None)
    assert result == "fresh"
    row = dict(con.execute(
        "SELECT * FROM candidate_targets WHERE id='policy'").fetchone())
    assert row["intel_state"] == "fresh"
    assert row["state"] == "ready"
    assert "No automated scanning" in row["intel_policy_md"]
    assert row["intel_expires_at"] is not None
    from datetime import datetime, timedelta, timezone
    exp = datetime.fromisoformat(
        str(row["intel_expires_at"]).replace("Z", "+00:00"))
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    delta = exp - datetime.now(timezone.utc)
    assert timedelta(days=6, hours=23) < delta <= timedelta(days=7, minutes=1)


def test_fetch_intel_gagal_set_stale(fresh):
    con = get_conn()
    now = now_utc()
    con.execute(
        "INSERT INTO candidate_targets (id, platform, in_scope_hosts,"
        " probe_state, intel_state, state, created_at, updated_at)"
        " VALUES ('bad404', 'bugcrowd', '[\"q.example\"]', 'probed',"
        " 'none', 'candidate', ?, ?)", (now, now))
    con.commit()
    disc.set_http_factory(_mock_factory(
        lambda request: httpx.Response(404)))
    try:
        with pytest.raises(RuntimeError):
            disc.fetch_intel(con, "bad404")
    finally:
        disc.set_http_factory(None)
    row = dict(con.execute(
        "SELECT intel_state FROM candidate_targets WHERE id='bad404'").fetchone())
    assert row["intel_state"] == "stale"


def test_schedule_top_intel_hanya_stale(fresh):
    con = get_conn()
    now = now_utc()
    con.execute(
        "INSERT INTO candidate_targets (id, platform, in_scope_hosts,"
        " probe_state, intel_state, state, created_at, updated_at)"
        " VALUES ('need', 'bugcrowd', '[\"n.example\"]', 'probed',"
        " 'none', 'candidate', ?, ?)", (now, now))
    con.execute(
        "INSERT INTO candidate_targets (id, platform, in_scope_hosts,"
        " probe_state, intel_state, intel_policy_md, intel_expires_at,"
        " state, created_at, updated_at)"
        " VALUES ('have', 'bugcrowd', '[\"h.example\"]', 'probed',"
        " 'fresh', 'md', '2099-01-01T00:00:00Z', 'ready', ?, ?)", (now, now))
    con.commit()
    disc.set_http_factory(_mock_factory(
        lambda request: httpx.Response(200, text="# Rules")))
    try:
        done = disc.schedule_top_intel(con, top_n=5)
    finally:
        disc.set_http_factory(None)
    assert done == ["need"]


# --- import operator ------------------------------------------------------------------

def _ready_candidate(con, slug="imp", intel_state="fresh"):
    now = now_utc()
    con.execute(
        "INSERT INTO candidate_targets (id, platform, name, in_scope_hosts,"
        " probe_state, intel_state, intel_policy_md, intel_expires_at,"
        " max_payout, login_gate, state, created_at, updated_at)"
        " VALUES (?, 'bugcrowd', 'Imported', '[\"imp.example\"]', 'probed',"
        " ?, 'md', '2099-01-01T00:00:00Z', 700.0, 'accept', 'ready', ?, ?)",
        (slug, intel_state, now, now))
    con.commit()


def test_import_buat_target_queued_dan_kandidat_imported(fresh):
    con = get_conn()
    _ready_candidate(con)
    result = disc.import_candidate(con, "imp", actor="op-d")
    assert result["target_id"] == "imp"
    t = dict(con.execute("SELECT * FROM targets WHERE id='imp'").fetchone())
    assert t["status"] == "queued"
    assert t["platform"] == "bugcrowd"
    assert t["primary_host"] == "imp.example"
    assert json.loads(t["in_scope_hosts"]) == ["imp.example"]
    assert t["login_required"] == 0  # accept, bukan accept_manual
    cand = dict(con.execute(
        "SELECT state FROM candidate_targets WHERE id='imp'").fetchone())
    assert cand["state"] == "imported"


def test_import_accept_manual_set_login_required(fresh):
    con = get_conn()
    now = now_utc()
    con.execute(
        "INSERT INTO candidate_targets (id, platform, in_scope_hosts,"
        " probe_state, intel_state, intel_policy_md, intel_expires_at,"
        " login_gate, state, created_at, updated_at)"
        " VALUES ('man', 'bugcrowd', '[\"m.example\"]', 'probed', 'fresh',"
        " 'md', '2099-01-01T00:00:00Z', 'accept_manual', 'ready', ?, ?)",
        (now, now))
    con.commit()
    disc.import_candidate(con, "man", actor="op-d")
    t = dict(con.execute("SELECT * FROM targets WHERE id='man'").fetchone())
    assert t["login_required"] == 1


def test_import_stale_intel_fetch_on_demand(fresh):
    con = get_conn()
    _ready_candidate(con, slug="stale1", intel_state="stale")
    con.execute("UPDATE candidate_targets SET intel_expires_at=NULL,"
                " intel_policy_md=NULL WHERE id='stale1'")
    con.commit()
    fetched = []
    real_fetch = disc.fetch_intel

    def spy(con_, slug_):
        fetched.append(slug_)
        return real_fetch(con_, slug_)

    disc.set_http_factory(_mock_factory(
        lambda request: httpx.Response(200, text="# fresh rules")))
    orig = disc.fetch_intel
    disc.fetch_intel = spy
    try:
        disc.import_candidate(con, "stale1", actor="op-d")
    finally:
        disc.fetch_intel = orig
        disc.set_http_factory(None)
    assert fetched == ["stale1"]
    t = dict(con.execute("SELECT * FROM targets WHERE id='stale1'").fetchone())
    assert t["status"] == "queued"


def test_import_ditolak_untuk_rejected_dan_sudah_imported(fresh):
    con = get_conn()
    now = now_utc()
    con.execute(
        "INSERT INTO candidate_targets (id, platform, probe_state, state,"
        " created_at, updated_at) VALUES ('rej', 'bugcrowd', 'probed',"
        " 'rejected', ?, ?)", (now, now))
    _ready_candidate(con, slug="done")
    disc.import_candidate(con, "done", actor="op-d")
    with pytest.raises(ValueError):
        disc.import_candidate(con, "rej", actor="op-d")
    with pytest.raises(ValueError):
        disc.import_candidate(con, "done", actor="op-d")
    with pytest.raises(LookupError):
        disc.import_candidate(con, "ghost", actor="op-d")


# --- API ------------------------------------------------------------------------------

def test_api_discover_operator_only(client, live_mock):
    r = client.post("/api/targets/discover", headers=_operator(), json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["added"] == 2
    assert set(body["sources_ok"]) == {"bountyindex", "bounty-targets-data"}
    assert body["probe"]["probed"] == 2
    # viewer tidak boleh
    r2 = client.post("/api/targets/discover", headers=_viewer(), json={})
    assert r2.status_code == 403
    # tanpa token
    r3 = client.post("/api/targets/discover", json={})
    assert r3.status_code == 401


def test_api_candidates_read(client, live_mock):
    client.post("/api/targets/discover", headers=_operator(), json={})
    r = client.get("/api/targets/candidates", headers=_operator())
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 2
    item = body["items"][0]
    assert "intel_policy_md" not in item  # tidak bocor, hanya preview
    assert "intel_policy_len" in item


def test_api_import_flow_lengkap(client, live_mock):
    client.post("/api/targets/discover", headers=_operator(), json={})
    # schedule-intel top-N -> kandidat jadi ready + intel fresh
    r = client.post("/api/targets/candidates/alpha/schedule-intel",
                    headers=_operator())
    assert r.status_code == 200, r.text
    assert r.json()["fetched"] == ["alpha"]
    # import -> target queued
    r2 = client.post("/api/targets/candidates/alpha/import",
                     headers=_operator())
    assert r2.status_code == 201, r.text
    assert r2.json()["target_id"] == "alpha"
    # target muncul di /api/targets
    r3 = client.get("/api/targets/alpha", headers=_operator())
    assert r3.status_code == 200
    assert r3.json()["status"] == "queued"
    # import kedua kali -> 409
    r4 = client.post("/api/targets/candidates/alpha/import",
                     headers=_operator())
    assert r4.status_code == 409


def test_api_import_kandidat_tak_ada_404(client, fresh):
    r = client.post("/api/targets/candidates/ghost/import",
                    headers=_operator())
    assert r.status_code == 404


def test_api_discover_semua_sumber_mati_503(client, fresh, monkeypatch):
    def handler(request):
        return httpx.Response(503)
    disc.set_http_factory(_mock_factory(handler))
    try:
        r = client.post("/api/targets/discover", headers=_operator(), json={})
    finally:
        disc.set_http_factory(None)
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "discovery_unavailable"

def test_build_intel_block_kandidat_ada(fresh):
    con = get_conn()
    _ready_candidate(con)
    con.execute("UPDATE candidate_targets SET"
                " intel_policy_md='# Rules\nNo automated scanning.'"
                " WHERE id='imp'")
    con.commit()
    from controlplane.agent.prompt import build_intel_block
    block = build_intel_block(con, "imp")
    assert "Imported" in block
    assert "700.0" in block
    assert "No automated scanning" in block


def test_build_intel_block_tanpa_kandidat_marker(fresh):
    con = get_conn()
    from controlplane.agent.prompt import build_intel_block
    block = build_intel_block(con, "no-such")
    assert "belum ada intel" in block


def test_render_task_prompt_worker_isi_intel_placeholder(fresh):
    con = get_conn()
    _ready_candidate(con)
    from controlplane.agent.prompt import render_task_prompt
    task = render_task_prompt(
        {"id": "imp", "in_scope_hosts": '["imp.example"]'}, [], role="worker")
    assert "{intel}" not in task
    assert "Imported" in task


# --- N23: discovery multi-platform (feed publik internet) ---------------------

H1 = [
    {"name": "H1 Bounty", "handle": "h1bounty", "url": "https://hackerone.com/h1bounty",
     "submission_state": "open", "offers_bounties": True, "targets": {"in_scope": [
         {"asset_identifier": "*.h1.example", "asset_type": "WILDCARD"},
         {"asset_identifier": "api.h1.example", "asset_type": "URL"},
         {"asset_identifier": "https://github.com/h1/repo", "asset_type": "SOURCE_CODE"},
     ]}},
    {"name": "Closed H1", "handle": "closedh1", "url": "https://hackerone.com/closedh1",
     "submission_state": "closed", "targets": {"in_scope": []}},
]


def _handler_multi(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    if "hackerone_data.json" in url:
        return httpx.Response(200, json=H1)
    if "intigriti_data.json" in url:
        return httpx.Response(200, json=[
            {"name": "Inti", "handle": "inti", "status": "open",
             "confidentiality_level": "public",
             "url": "https://app.intigriti.com/programs/inti/inti/detail",
             "targets": {"in_scope": [{"type": "url", "endpoint": "inti.example"}]}}])
    if "yeswehack_data.json" in url:
        return httpx.Response(200, json=[
            {"id": "yw", "name": "YW", "public": True, "disabled": False,
             "max_bounty": 3000,
             "targets": {"in_scope": [{"target": "https://yw.example/app",
                                       "type": "web-application"}]}}])
    return httpx.Response(200)


def test_ingest_hackerone_dari_feed_publik(fresh):
    disc.set_http_factory(_mock_factory(_handler_multi))
    try:
        added, sources = disc.ingest(get_conn(), platform="hackerone")
    finally:
        disc.set_http_factory(None)
    assert added == 1  # closed ditolak
    assert sources == ["bounty-targets-data-hackerone"]
    row = dict(get_conn().execute(
        "SELECT * FROM candidate_targets WHERE id='h1bounty'").fetchone())
    assert row["platform"] == "hackerone"
    hosts = json.loads(row["in_scope_hosts"])
    assert "*.h1.example" in hosts and "api.h1.example" in hosts


def test_ingest_intigriti_dan_yeswehack(fresh):
    disc.set_http_factory(_mock_factory(_handler_multi))
    try:
        i_added, _ = disc.ingest(get_conn(), platform="intigriti")
        y_added, _ = disc.ingest(get_conn(), platform="yeswehack")
    finally:
        disc.set_http_factory(None)
    assert i_added == 1 and y_added == 1
    con = get_conn()
    ini = dict(con.execute("SELECT * FROM candidate_targets WHERE id='inti'").fetchone())
    assert ini["platform"] == "intigriti"
    assert json.loads(ini["in_scope_hosts"]) == ["inti.example"]
    yw = dict(con.execute("SELECT * FROM candidate_targets WHERE id='yw'").fetchone())
    assert yw["platform"] == "yeswehack"
    assert json.loads(yw["in_scope_hosts"]) == ["yw.example"]


def test_ingest_platform_tanpa_feed_raise_unavailable(fresh):
    with pytest.raises(disc.DiscoveryUnavailable):
        disc.ingest(get_conn(), platform="vdp")


def test_api_discover_platform_tak_berfeed_422(client, fresh):
    r = client.post("/api/targets/discover", headers=_operator(),
                    json={"platform": "vdp"})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "platform_not_supported"


# --- N37: feed independent (projectdiscovery/public-bugbounty-programs) -------

PD_YAML = """
programs:
  - name: Acme Direct
    url: https://acme.example/security
    bounty: true
    domains:
      - acme.example
      - api.acme.example
  - name: 4chan
    url: https://www.4chan.org/security
    bounty: false
    domains:
      - 4chan.org
  - name: H1 Duplicate
    url: https://hackerone.com/somedup
    domains:
      - dup.example
  - name: No Scope
    url: https://noscope.example/security
    domains: []
"""


def _handler_pd(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    if "public-bugbounty-programs" in url:
        return httpx.Response(200, text=PD_YAML)
    if "/security" in url or url.rstrip("/").endswith("acme.example"):
        return httpx.Response(200)
    return httpx.Response(200)


def test_ingest_independent_dari_feed_publik(fresh):
    con = get_conn()
    disc.set_http_factory(_mock_factory(_handler_pd))
    try:
        added, sources = disc.ingest(con, platform="independent")
    finally:
        disc.set_http_factory(None)
    assert added == 2  # acme direct + 4chan; duplikat H1 & tanpa-scope dibuang
    assert sources == [disc.SOURCE_PD]
    rows = {r["id"]: dict(r) for r in
            con.execute("SELECT * FROM candidate_targets").fetchall()}
    assert set(rows) == {"acmedirect", "4chan"}
    assert rows["acmedirect"]["platform"] == "independent"
    assert rows["acmedirect"]["source"] == "public-bugbounty-programs"
    hosts = json.loads(rows["acmedirect"]["in_scope_hosts"])
    assert "acme.example" in hosts and "api.acme.example" in hosts
    assert rows["acmedirect"]["max_payout"] is None


def test_ingest_independent_sumber_mati_raise(fresh):
    disc.set_http_factory(_mock_factory(lambda req: httpx.Response(503)))
    try:
        with pytest.raises(disc.DiscoveryUnavailable):
            disc.ingest(get_conn(), platform="independent")
    finally:
        disc.set_http_factory(None)


def test_parse_pd_yaml_toleran_payload_rusak():
    assert disc._parse_pd_yaml("not: [valid: yaml") == {}
    assert disc._parse_pd_yaml("") == {}


def test_import_independent_intel_pakai_scope_url(fresh):
    con = get_conn()
    now = now_utc()
    con.execute(
        "INSERT INTO candidate_targets (id, platform, name, in_scope_hosts,"
        " probe_state, intel_state, state, scope_url, created_at, updated_at)"
        " VALUES ('acmedirect', 'independent', 'Acme Direct',"
        " '[\"acme.example\"]', 'probed', 'none', 'candidate',"
        " 'https://acme.example/security', ?, ?)", (now, now))
    con.commit()
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if "acme.example" in str(request.url):
            return httpx.Response(200, text="<h1>Policy</h1><p>No automated scanning.</p>")
        return httpx.Response(404)

    disc.set_http_factory(_mock_factory(handler))
    try:
        disc.fetch_intel(con, "acmedirect")
    finally:
        disc.set_http_factory(None)
    assert seen == ["https://acme.example/security"]
    row = dict(con.execute(
        "SELECT intel_state, state FROM candidate_targets WHERE id='acmedirect'").fetchone())
    assert row["intel_state"] == "fresh" and row["state"] == "ready"


def test_liveness_independent_pakai_scope_url(fresh):
    con = get_conn()
    now = now_utc()
    con.execute(
        "INSERT INTO candidate_targets (id, platform, name, in_scope_hosts,"
        " state, probe_state, scope_url, created_at, updated_at)"
        " VALUES ('livepd', 'independent', 'Live PD',"
        " '[\"livepd.example\"]', 'new', 'unprobed',"
        " 'https://livepd.example/security', ?, ?)", (now, now))
    con.commit()
    seen = []
    disc.set_http_factory(_mock_factory(lambda r: (seen.append(str(r.url)) or httpx.Response(200))))
    try:
        run_id = disc.start_run(con)
        disc.triage(con, run_id)
    finally:
        disc.set_http_factory(None)
    assert seen and "livepd.example" in seen[0]
    row = dict(con.execute(
        "SELECT probe_state, state FROM candidate_targets WHERE id='livepd'").fetchone())
    assert row["probe_state"] in ("probed", "probe_failed")
    assert row["state"] == "candidate"


def test_api_discover_platform_hackerone_teruskan(fresh, live_mock):
    added, sources = disc.ingest(get_conn(), platform="bugcrowd")
    assert added == 2  # jalur bugcrowd tetap seperti semula
    assert set(sources) == {"bountyindex", "bounty-targets-data"}


# --- N24: saturasi dari endpoint statistik JSON + zombie probe reset ---------

def test_saturation_parse_json_statistik(fresh):
    disc.set_http_factory(_mock_factory(
        lambda req: httpx.Response(200, json={
            "rewardedVulnerabilities": 84, "averagePayout": None})))
    try:
        with disc._client() as c:
            rewarded, avg = disc._saturation(c, "lime")
    finally:
        disc.set_http_factory(None)
    assert rewarded == 84
    assert avg is None


def test_saturation_parse_avg_berformat_dolar(fresh):
    disc.set_http_factory(_mock_factory(
        lambda req: httpx.Response(200, json={
            "rewardedVulnerabilities": 129, "averagePayout": "$9,391.17"})))
    try:
        with disc._client() as c:
            rewarded, avg = disc._saturation(c, "auth0-okta")
    finally:
        disc.set_http_factory(None)
    assert rewarded == 129
    assert avg == 9391.17


def test_saturation_html_lama_tidak_lagi_dipakai(fresh):
    disc.set_http_factory(_mock_factory(
        lambda req: httpx.Response(200, text="<html>no stats</html>")))
    try:
        with disc._client() as c:
            rewarded, avg = disc._saturation(c, "x")
    finally:
        disc.set_http_factory(None)
    assert (rewarded, avg) == (None, None)


def test_triage_reset_probing_zombie(fresh):
    con = get_conn()
    now = now_utc()
    con.execute(
        "INSERT INTO candidate_targets (id, platform, in_scope_hosts,"
        " probe_state, state, created_at, updated_at)"
        " VALUES ('zombie', 'bugcrowd', '[\"z.example\"]', 'probing',"
        " 'candidate', ?, ?)", (now, now))
    con.commit()
    disc.set_http_factory(_mock_factory(_handler_triage))
    try:
        run_id = disc.start_run(con)
        disc.triage(con, run_id)
    finally:
        disc.set_http_factory(None)
    row = dict(con.execute(
        "SELECT probe_state FROM candidate_targets WHERE id='zombie'").fetchone())
    assert row["probe_state"] != "probing"


def test_llm_error_key_tak_terbaca_beri_alasan(fresh):
    con = get_conn()
    con.execute("INSERT INTO model_providers (id, name, base_url, api_key_ref)"
                " VALUES ('p1', 'P', 'http://mock', 'tidak-ada.txt')")
    con.execute("INSERT INTO role_settings (role, provider_id, model_id)"
                " VALUES ('triage', 'p1', 'm1')")
    con.commit()
    out = disc.llm_suggest_candidates(con, "run", "bugcrowd", None, "p1", "m1")
    assert out["skipped"].startswith("provider_error:ProviderError:")
    assert "api_key_ref" in out["skipped"]


def test_llm_error_http_status_disertakan(fresh, monkeypatch):
    con = get_conn()
    con.execute("INSERT INTO model_providers (id, name, base_url, api_key_ref)"
                " VALUES ('p1', 'P', 'http://mock', 'key.txt')")
    con.execute("INSERT INTO role_settings (role, provider_id, model_id)"
                " VALUES ('triage', 'p1', 'm1')")
    con.commit()
    from controlplane.agent.client import AgentClient, ProviderHTTPError

    def boom(self, *a, **k):
        raise ProviderHTTPError(401)

    monkeypatch.setattr(AgentClient, "chat", boom)
    out = disc.llm_suggest_candidates(con, "run", "bugcrowd", None, "p1", "m1")
    assert out["skipped"] == "provider_error:ProviderHTTPError:401"


# --- N27: intel policy disimpan sebagai teks, bukan HTML mentah ---------------

def test_html_to_text_membersihkan_tag_dan_script():
    html = (
        "<!DOCTYPE html><html><head><style>.x{color:red}</style>"
        "<script>var secret=1;</script></head><body>"
        "<h1>Program Rules</h1><p>No automated scanning.</p>"
        "<ul><li>In scope: *.example.com</li></ul></body></html>"
    )
    text = disc.html_to_text(html)
    assert "<" not in text and "DOCTYPE" not in text
    assert "var secret" not in text and "color:red" not in text
    assert "Program Rules" in text
    assert "No automated scanning." in text
    assert "*.example.com" in text


def test_html_to_text_batas_ukuran():
    text = disc.html_to_text("<p>" + ("a" * 50000) + "</p>")
    assert len(text) <= disc.POLICY_TEXT_MAX


def test_fetch_intel_menyimpan_teks_bukan_html(fresh):
    con = get_conn()
    now = now_utc()
    con.execute(
        "INSERT INTO candidate_targets (id, platform, in_scope_hosts,"
        " probe_state, intel_state, state, created_at, updated_at)"
        " VALUES ('pol', 'bugcrowd', '[\"p.example\"]', 'probed',"
        " 'none', 'candidate', ?, ?)", (now, now))
    con.commit()
    page = ("<!DOCTYPE html><html><body><h1>Policy</h1>"
            "<script>evil()</script><p>Out of scope: admin.example.</p></body></html>")
    disc.set_http_factory(_mock_factory(lambda r: httpx.Response(200, text=page)))
    try:
        disc.fetch_intel(con, "pol")
    finally:
        disc.set_http_factory(None)
    md = con.execute(
        "SELECT intel_policy_md FROM candidate_targets WHERE id='pol'").fetchone()[0]
    assert "<html" not in md and "DOCTYPE" not in md and "evil()" not in md
    assert "Out of scope: admin.example." in md
