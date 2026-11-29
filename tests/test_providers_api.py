"""Tes API provider/model/role settings (TN0.3–TN0.7, 04-api-spec.md #26–#33).

Fokus utama (aturan keras #6): key yang dikirim lewat API tidak boleh muncul
di respons mana pun, di seluruh isi DB, atau di file log.

Tidak ada panggilan jaringan nyata: `POST /api/providers/{id}/test` memakai
`httpx.MockTransport` yang dipasang di seam `routers.providers._TRANSPORT`.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3

import httpx
import pytest
from fastapi.testclient import TestClient

import controlplane.db.conn as conn_mod
import controlplane.secrets as secret_store
from controlplane.api import auth
from controlplane.api.routers import providers as providers_router
from controlplane.db import migrate as migrate_mod
from controlplane.db.seed import seed_switches

SECRET = "sk-rahasia-uji-123"


# --- fixtures -----------------------------------------------------------------

@pytest.fixture()
def env(tmp_path, monkeypatch):
    """DB fresh + CP_SECRETS_DIR di tmp_path (di luar DB)."""
    db_path = tmp_path / "control_n0_api.db"
    secrets_dir = tmp_path / "secrets"
    monkeypatch.setattr(conn_mod, "DB_PATH", str(db_path))
    monkeypatch.setenv("CP_SECRETS_DIR", str(secrets_dir))
    conn_mod._local.con = None
    migrate_mod.migrate()
    seed_switches()
    from controlplane.api.main import create_app
    client = TestClient(create_app())
    return {"client": client, "tmp": tmp_path, "secrets": secrets_dir,
            "db_path": db_path, "con": conn_mod.get_conn()}


@pytest.fixture()
def op(env):
    token, _row = auth.create_token("op-n0", "operator")
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def viewer(env):
    token, _row = auth.create_token("view-n0", "viewer")
    return {"Authorization": f"Bearer {token}"}


def _new_provider(env, headers, name="prov-a", key=SECRET, base_url="http://127.0.0.1:9/v1"):
    return env["client"].post("/api/providers", headers=headers,
                              json={"name": name, "base_url": base_url, "api_key": key})


def _all_db_text(db_path) -> str:
    """Seluruh isi DB (semua tabel, semua kolom) sebagai satu string.

    Dipakai untuk membuktikan key tidak tersimpan di mana pun.
    """
    con = sqlite3.connect(str(db_path))
    try:
        chunks: list[str] = []
        tables = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")]
        for table in tables:
            for row in con.execute(f'SELECT * FROM "{table}"'):
                chunks.append(" ".join("" if v is None else str(v) for v in row))
        return "\n".join(chunks)
    finally:
        con.close()


# --- TN0.3 penyimpanan rahasia -------------------------------------------------

def test_post_provider_menulis_file_key_mode_0600(env, op):
    r = _new_provider(env, op)
    assert r.status_code == 201, r.text
    provider_id = r.json()["id"]

    path = env["secrets"] / f"provider-{provider_id}.key"
    assert path.exists(), "key wajib ditulis ke CP_SECRETS_DIR/provider-<id>.key"
    assert path.read_text(encoding="utf-8") == SECRET

    if os.name != "posix":
        pytest.skip("mode file POSIX (0600) tidak dapat diverifikasi di Windows: "
                    "os.chmod di Windows tidak menyimpan bit permission POSIX; "
                    "tes mode dijalankan di Linux/CI")
    import stat
    assert oct(stat.S_IMODE(os.stat(path).st_mode)) == "0o600"
    assert oct(stat.S_IMODE(os.stat(env["secrets"]).st_mode)) == "0o700"


def test_gagal_tulis_key_tidak_membuat_row_provider(env, op, monkeypatch):
    """Penulisan rahasia gagal -> tidak ada provider (tidak ada ref yatim)."""
    def boom(*_a, **_kw):
        raise secret_store.SecretWriteError("gagal menulis file rahasia: OSError")
    monkeypatch.setattr(secret_store, "write_key", boom)

    r = _new_provider(env, op)
    assert r.status_code == 500, r.text
    assert r.json()["error"]["code"] == "secret_write_failed"
    assert env["con"].execute("SELECT COUNT(*) AS n FROM model_providers").fetchone()["n"] == 0


def test_api_key_ref_menunjuk_path_dan_bukan_nilai_key(env, op):
    r = _new_provider(env, op)
    provider_id = r.json()["id"]
    row = env["con"].execute("SELECT api_key_ref FROM model_providers WHERE id=?",
                             (provider_id,)).fetchone()
    assert row["api_key_ref"].endswith(f"provider-{provider_id}.key")
    assert row["api_key_ref"].startswith(str(env["secrets"]))
    assert SECRET not in row["api_key_ref"]


# --- TN0.4 CRUD ---------------------------------------------------------------

def test_get_providers_tidak_mengembalikan_key_maupun_ref(env, op, viewer):
    _new_provider(env, op)
    for headers in (op, viewer):
        r = env["client"].get("/api/providers", headers=headers)
        assert r.status_code == 200, r.text
        body = r.text
        assert SECRET not in body
        assert "api_key_ref" not in body
        assert "api_key" not in body
        item = r.json()["items"][0]
        assert set(item) == {"id", "name", "base_url", "api_mode", "enabled",
                             "created_at", "updated_at"}


def test_post_provider_respons_tanpa_key(env, op):
    r = _new_provider(env, op)
    assert r.status_code == 201, r.text
    body = r.text
    assert SECRET not in body
    assert "api_key" not in body
    assert "api_key_ref" not in body
    data = r.json()
    assert data["name"] == "prov-a"
    assert data["enabled"] is True
    assert data["api_mode"] == "chat_completions"
    assert data["base_url"] == "http://127.0.0.1:9/v1"


def test_post_provider_nama_duplikat_409(env, op):
    assert _new_provider(env, op, name="sama").status_code == 201
    r = _new_provider(env, op, name="sama")
    assert r.status_code == 409, r.text
    assert r.json()["error"]["code"] == "duplicate_provider"


def test_post_provider_butuh_operator(env, viewer):
    r = _new_provider(env, viewer)
    assert r.status_code == 403, r.text


def test_patch_provider_menulis_ulang_file_key(env, op):
    provider_id = _new_provider(env, op).json()["id"]
    new_key = "sk-kunci-baru-456"
    r = env["client"].patch(f"/api/providers/{provider_id}", headers=op,
                            json={"api_key": new_key, "base_url": "http://127.0.0.1:10/v1"})
    assert r.status_code == 200, r.text
    assert new_key not in r.text
    path = env["secrets"] / f"provider-{provider_id}.key"
    assert path.read_text(encoding="utf-8") == new_key
    assert r.json()["base_url"] == "http://127.0.0.1:10/v1"


def test_patch_provider_404(env, op):
    r = env["client"].patch("/api/providers/tidak-ada", headers=op, json={"enabled": False})
    assert r.status_code == 404


def test_patch_enabled_false_terlihat_di_list(env, op):
    provider_id = _new_provider(env, op).json()["id"]
    env["client"].patch(f"/api/providers/{provider_id}", headers=op, json={"enabled": False})
    items = env["client"].get("/api/providers", headers=op, params={"enabled": "true"}).json()["items"]
    assert items == []
    items_all = env["client"].get("/api/providers", headers=op).json()["items"]
    assert items_all[0]["enabled"] is False


def test_delete_provider_dipakai_role_409_provider_in_use(env, op):
    provider_id = _new_provider(env, op).json()["id"]
    env["con"].execute(
        "INSERT INTO model_catalog (provider_id, model_id) VALUES (?, 'm1')", (provider_id,))
    env["con"].commit()
    assert env["client"].patch("/api/settings/roles/worker", headers=op,
                               json={"provider_id": provider_id, "model_id": "m1"}).status_code == 200

    r = env["client"].delete(f"/api/providers/{provider_id}", headers=op)
    assert r.status_code == 409, r.text
    err = r.json()["error"]
    assert err["code"] == "provider_in_use"
    assert err["details"]["roles"] == ["worker"]
    # provider + file key tetap ada
    assert (env["secrets"] / f"provider-{provider_id}.key").exists()


def test_delete_provider_lepas_204_dan_hapus_file_key(env, op):
    provider_id = _new_provider(env, op).json()["id"]
    path = env["secrets"] / f"provider-{provider_id}.key"
    assert path.exists()

    r = env["client"].delete(f"/api/providers/{provider_id}", headers=op)
    assert r.status_code == 204, r.text
    assert r.content == b""
    assert not path.exists(), "file rahasia ikut terhapus bersama provider"
    assert env["client"].get("/api/providers", headers=op).json()["total"] == 0


def test_delete_provider_404(env, op):
    assert env["client"].delete("/api/providers/tidak-ada", headers=op).status_code == 404


# --- TN0.5 test koneksi + katalog ---------------------------------------------

def _install_transport(monkeypatch, handler):
    calls: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return handler(request)

    monkeypatch.setattr(providers_router, "_TRANSPORT", httpx.MockTransport(wrapped))
    return calls


def test_provider_test_sukses_mengisi_katalog(env, op, monkeypatch):
    provider_id = _new_provider(env, op, base_url="http://fake-provider/v1").json()["id"]

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/v1/models"
        assert request.headers["authorization"] == f"Bearer {SECRET}"
        return httpx.Response(200, json={"data": [
            {"id": "boz/qwen-4-max", "context_length": 131072},
            {"id": "model-tanpa-ctx"},
        ]})

    calls = _install_transport(monkeypatch, handler)
    r = env["client"].post(f"/api/providers/{provider_id}/test", headers=op)
    assert r.status_code == 200, r.text
    assert len(calls) == 1
    data = r.json()
    assert data["ok"] is True
    assert data["latency_ms"] >= 0
    assert {m["model_id"] for m in data["models"]} == {"boz/qwen-4-max", "model-tanpa-ctx"}
    assert SECRET not in r.text

    rows = env["con"].execute(
        "SELECT model_id, context_length, fetched_at FROM model_catalog WHERE provider_id=?"
        " ORDER BY model_id", (provider_id,)).fetchall()
    assert [r["model_id"] for r in rows] == ["boz/qwen-4-max", "model-tanpa-ctx"]
    assert rows[0]["context_length"] == 131072
    assert rows[1]["context_length"] is None
    assert all(r["fetched_at"] for r in rows), "fetched_at wajib terisi"

    # event provider.changed action=tested, tanpa rahasia
    events = env["con"].execute(
        "SELECT payload FROM pipeline_events WHERE event_type='provider.changed'").fetchall()
    payloads = " ".join(e["payload"] for e in events)
    assert "tested" in payloads
    assert SECRET not in payloads


def test_provider_test_gagal_koneksi_502_tanpa_key(env, op, monkeypatch):
    provider_id = _new_provider(env, op).json()["id"]

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    _install_transport(monkeypatch, handler)
    r = env["client"].post(f"/api/providers/{provider_id}/test", headers=op)
    assert r.status_code == 502, r.text
    assert r.json()["error"]["code"] == "provider_unreachable"
    assert SECRET not in r.text
    assert env["con"].execute(
        "SELECT COUNT(*) AS n FROM model_catalog").fetchone()["n"] == 0


def test_provider_test_401_provider_502_unauthorized(env, op, monkeypatch):
    provider_id = _new_provider(env, op).json()["id"]

    def handler(_request: httpx.Request) -> httpx.Response:
        # Body sengaja memantulkan header — tidak boleh sampai ke respons kita.
        return httpx.Response(401, json={"error": f"bad key {SECRET}"})

    _install_transport(monkeypatch, handler)
    r = env["client"].post(f"/api/providers/{provider_id}/test", headers=op)
    assert r.status_code == 502, r.text
    assert r.json()["error"]["code"] == "provider_unauthorized"
    assert SECRET not in r.text


def test_provider_test_404(env, op):
    assert env["client"].post("/api/providers/tidak-ada/test", headers=op).status_code == 404


def test_provider_test_refresh_menghapus_model_lama(env, op, monkeypatch):
    provider_id = _new_provider(env, op).json()["id"]

    _install_transport(monkeypatch, lambda _r: httpx.Response(200, json={"data": [{"id": "lama"}]}))
    env["client"].post(f"/api/providers/{provider_id}/test", headers=op)
    _install_transport(monkeypatch, lambda _r: httpx.Response(200, json={"data": [{"id": "baru"}]}))
    env["client"].post(f"/api/providers/{provider_id}/test", headers=op)

    models = [m["model_id"] for m in
              env["client"].get("/api/models", headers=op).json()["items"]]
    assert models == ["baru"], "cache katalog = daftar terkini, bukan akumulasi"


def test_get_models_filter_dan_total(env, op, monkeypatch):
    provider_id = _new_provider(env, op).json()["id"]
    _install_transport(monkeypatch, lambda _r: httpx.Response(200, json={"data": [
        {"id": "alpha/one"}, {"id": "alpha/two"}, {"id": "beta/three"}]}))
    env["client"].post(f"/api/providers/{provider_id}/test", headers=op)

    r = env["client"].get("/api/models", headers=op, params={"q": "alpha"})
    assert r.status_code == 200
    assert r.json()["total"] == 2
    r2 = env["client"].get("/api/models", headers=op, params={"provider_id": provider_id})
    assert r2.json()["total"] == 3


# --- TN0.6 role settings ------------------------------------------------------

def _provider_with_model(env, op, monkeypatch, name="prov-r", model="m-alpha"):
    provider_id = _new_provider(env, op, name=name).json()["id"]
    _install_transport(monkeypatch, lambda _r: httpx.Response(
        200, json={"data": [{"id": model}]}))
    env["client"].post(f"/api/providers/{provider_id}/test", headers=op)
    return provider_id


def test_role_settings_list_role_belum_diset_null(env, viewer):
    r = env["client"].get("/api/settings/roles", headers=viewer)
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert [i["role"] for i in items] == ["worker", "verifier", "judge", "triage"]
    assert all(i["provider_id"] is None for i in items)
    assert all(i["applies_to"] == "next_runs" for i in items)


def test_patch_role_menyimpan_dan_menulis_event(env, op, monkeypatch):
    provider_id = _provider_with_model(env, op, monkeypatch)

    r = env["client"].patch("/api/settings/roles/worker", headers=op, json={
        "provider_id": provider_id, "model_id": "m-alpha",
        "temperature": 0.3, "max_steps": 25})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["role"] == "worker"
    assert data["provider_id"] == provider_id
    assert data["model_id"] == "m-alpha"
    assert data["temperature"] == 0.3
    assert data["max_steps"] == 25
    assert data["applies_to"] == "next_runs"

    row = env["con"].execute("SELECT * FROM role_settings WHERE role='worker'").fetchone()
    assert row["model_id"] == "m-alpha" and row["max_steps"] == 25

    events = env["con"].execute(
        "SELECT payload FROM pipeline_events WHERE event_type='settings.changed'").fetchall()
    assert len(events) == 1
    payload = json.loads(events[0]["payload"])
    assert payload == {"role": "worker", "provider_id": provider_id, "model_id": "m-alpha",
                       "max_steps": 25, "temperature": 0.3,
                       "context_compact_ratio": 0.8}


def test_patch_role_model_tidak_ada_di_katalog_422(env, op, monkeypatch):
    provider_id = _provider_with_model(env, op, monkeypatch)
    r = env["client"].patch("/api/settings/roles/worker", headers=op,
                            json={"provider_id": provider_id, "model_id": "tidak-ada"})
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == "unknown_model"
    assert env["con"].execute("SELECT COUNT(*) AS n FROM role_settings").fetchone()["n"] == 0


def test_patch_role_tidak_valid_422(env, op, monkeypatch):
    provider_id = _provider_with_model(env, op, monkeypatch)
    r = env["client"].patch("/api/settings/roles/supervisor", headers=op,
                            json={"provider_id": provider_id, "model_id": "m-alpha"})
    assert r.status_code == 422, r.text


def test_patch_role_provider_tidak_ada_404(env, op):
    r = env["client"].patch("/api/settings/roles/worker", headers=op,
                            json={"provider_id": "hantu", "model_id": "m"})
    assert r.status_code == 404, r.text


def test_patch_role_butuh_operator(env, viewer, op, monkeypatch):
    provider_id = _provider_with_model(env, op, monkeypatch)
    r = env["client"].patch("/api/settings/roles/worker", headers=viewer,
                            json={"provider_id": provider_id, "model_id": "m-alpha"})
    assert r.status_code == 403, r.text


def test_patch_role_temperature_di_luar_batas_422(env, op, monkeypatch):
    provider_id = _provider_with_model(env, op, monkeypatch)
    for bad in (-0.1, 2.5):
        r = env["client"].patch("/api/settings/roles/worker", headers=op,
                                json={"provider_id": provider_id, "model_id": "m-alpha",
                                      "temperature": bad})
        assert r.status_code == 422, f"temperature={bad} harus 422: {r.text}"


def test_empat_role_dapat_diset(env, op, monkeypatch):
    """Empat peran bisa diset. `judge` WAJIB di lane berbeda dari worker (F-21).

    Sebelum guard N3 ada, tes ini menyetel keempat peran ke provider+model yang
    sama dan lulus. Itu justru perilaku yang dilarang D-19: hakim independen
    tidak boleh memakai model yang sama dengan worker. Jadi tes diubah mengikuti
    invarian baru — bukan guard-nya yang dilonggarkan.
    """
    worker_provider = _provider_with_model(env, op, monkeypatch, name="prov-w")
    judge_provider = _provider_with_model(env, op, monkeypatch, name="prov-j",
                                          model="m-beta")

    for role in ("worker", "verifier", "triage"):
        r = env["client"].patch(f"/api/settings/roles/{role}", headers=op,
                                json={"provider_id": worker_provider, "model_id": "m-alpha"})
        assert r.status_code == 200, f"{role}: {r.text}"

    r = env["client"].patch("/api/settings/roles/judge", headers=op,
                            json={"provider_id": judge_provider, "model_id": "m-beta"})
    assert r.status_code == 200, f"judge: {r.text}"

    items = {i["role"]: i for i in
             env["client"].get("/api/settings/roles", headers=op).json()["items"]}
    assert items["worker"]["provider_id"] == worker_provider
    assert items["judge"]["provider_id"] == judge_provider
    assert items["judge"]["provider_id"] != items["worker"]["provider_id"]


def test_judge_lane_sama_dengan_worker_ditolak_422(env, op, monkeypatch):
    """Guard D-19: judge tidak boleh berbagi provider+model dengan worker."""
    provider_id = _provider_with_model(env, op, monkeypatch)
    r = env["client"].patch("/api/settings/roles/worker", headers=op,
                            json={"provider_id": provider_id, "model_id": "m-alpha"})
    assert r.status_code == 200, r.text

    r = env["client"].patch("/api/settings/roles/judge", headers=op,
                            json={"provider_id": provider_id, "model_id": "m-alpha"})
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == "judge_lane_conflict"
    assert "PROVIDER" in r.json()["error"]["message"]

    # Ditolak berarti tidak ada yang tertulis: judge tetap kosong, tanpa event.
    items = {i["role"]: i for i in
             env["client"].get("/api/settings/roles", headers=op).json()["items"]}
    assert items["judge"]["provider_id"] is None


def test_judge_lane_sama_saat_worker_diubah_ditolak_422(env, op, monkeypatch):
    """Arah sebaliknya: judge sudah ada, worker diubah ke lane yang sama."""
    shared = _provider_with_model(env, op, monkeypatch, name="prov-shared")
    other = _provider_with_model(env, op, monkeypatch, name="prov-other",
                                 model="m-beta")

    r = env["client"].patch("/api/settings/roles/worker", headers=op,
                            json={"provider_id": other, "model_id": "m-beta"})
    assert r.status_code == 200, r.text
    r = env["client"].patch("/api/settings/roles/judge", headers=op,
                            json={"provider_id": shared, "model_id": "m-alpha"})
    assert r.status_code == 200, r.text

    # Worker dipindah ke lane judge -> harus ditolak, worker tetap di lane lama.
    r = env["client"].patch("/api/settings/roles/worker", headers=op,
                            json={"provider_id": shared, "model_id": "m-alpha"})
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == "judge_lane_conflict"

    items = {i["role"]: i for i in
             env["client"].get("/api/settings/roles", headers=op).json()["items"]}
    assert items["worker"]["provider_id"] == other


# --- TN0.7 registry -----------------------------------------------------------

def test_enam_event_baru_diterima(env, op):
    new_types = ["agent.step", "model.request", "model.response", "tool.result",
                 "provider.changed", "settings.changed"]
    for event_type in new_types:
        r = env["client"].post("/api/telemetry/event", headers=op, json={
            "agent_id": "worker", "event_type": event_type, "payload": {"k": 1}})
        assert r.status_code == 201, f"{event_type}: {r.text}"


def test_event_tidak_dikenal_tetap_422(env, op):
    r = env["client"].post("/api/telemetry/event", headers=op, json={
        "agent_id": "worker", "event_type": "agent.unknown", "payload": {}})
    assert r.status_code == 422, r.text


# --- anti-bocor (bukti utama aturan keras #6) ---------------------------------

def test_anti_bocor_key_di_response_db_dan_log(env, op, monkeypatch, caplog, capsys):
    """Key yang dikirim lewat POST tidak ada di: body, seluruh DB, dan log."""
    caplog.set_level(logging.DEBUG)

    r = _new_provider(env, op)
    assert r.status_code == 201, r.text

    # 1) respons
    assert SECRET not in r.text

    # 2) seluruh isi DB (semua tabel, semua kolom)
    snapshot = _all_db_text(env["db_path"])
    assert SECRET not in snapshot, "API key bocor ke DB"

    # 3) log: caplog (logging Python) + stderr/stdout yang ditangkap
    captured = "\n".join(rec.getMessage() for rec in caplog.records)
    out, err = capsys.readouterr()
    assert SECRET not in captured
    assert SECRET not in out
    assert SECRET not in err

    # 4) nama file rahasia juga tidak boleh memuat key
    for path in env["secrets"].iterdir():
        assert SECRET not in path.name


def test_anti_bocor_key_tidak_masuk_422_validation(env, op):
    """Body tidak valid pun tidak boleh memantulkan api_key di detail 422."""
    r = env["client"].post("/api/providers", headers=op,
                           json={"api_key": SECRET})  # name & base_url hilang
    assert r.status_code == 422, r.text
    assert SECRET not in r.text


def test_anti_bocor_saat_gagal_tulis_file(env, op, monkeypatch):
    def boom(*_a, **_kw):
        raise secret_store.SecretWriteError("gagal menulis file rahasia: OSError")
    monkeypatch.setattr(secret_store, "write_key", boom)
    r = _new_provider(env, op)
    assert r.status_code == 500
    assert SECRET not in r.text
    assert SECRET not in _all_db_text(env["db_path"])


def test_read_key_roundtrip(env, op):
    provider_id = _new_provider(env, op).json()["id"]
    assert secret_store.read_key(provider_id) == SECRET


def test_write_key_menolak_key_kosong(env):
    with pytest.raises(secret_store.SecretWriteError):
        secret_store.write_key("p-kosong", "")
