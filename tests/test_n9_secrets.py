"""Tes N9: read_secret_ref — kredensial target via file 0600, nilai tak pernah bocor.

Yang dibuktikan:
- file secret terbaca; output hanya NAMA key + penanda (ada), nilai tidak ada;
- file tidak ada -> error + daftar file tersedia + ajakan request_gate;
- path traversal di luar secrets_dir ditolak;
- verifier TIDAK punya tool read_secret_ref (isolasi peran);
- redact_text menutup password=/email=/user+password= sebelum masuk DB;
- prompt worker memuat instruksi kredensial; worker_prompt.md juga.
"""


import pytest

import controlplane.db.conn as conn_mod
from controlplane.agent import prompt as prompt_mod
from controlplane.agent.tools import (
    ToolExecContext,
    execute_tool,
    read_secret_ref,
    tool_specs,
)
from controlplane.api.redact import redact_text
from controlplane.db import migrate as migrate_mod
from controlplane.db.seed import seed_switches


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(conn_mod, "DB_PATH", str(tmp_path / "n9.db"))
    conn_mod._local.con = None
    migrate_mod.migrate()
    seed_switches()
    con = conn_mod.get_conn()
    con.execute(
        "INSERT INTO targets (id, program_name, platform, asset_type, primary_host, in_scope_hosts)"
        " VALUES ('t1','Uji','independent','web','app.example.com','[\"*.example.com\"]')")
    con.commit()
    return con


@pytest.fixture()
def secrets(tmp_path):
    d = tmp_path / "secrets"
    d.mkdir()
    return d


def _ctx(secrets_dir, **kw):
    return ToolExecContext(in_scope_hosts=["*.example.com"],
                           executors={"read_secret_ref": read_secret_ref},
                           secrets_dir=str(secrets_dir), **kw)


CREDS = "email=korban@x.com\npassword=SuperSecret123\ntotp_backup=jangan-dibaca\n"


# --- pembacaan file -----------------------------------------------------------

def test_file_secret_terbaca_tanpa_nilai(tmp_path, secrets):
    f = secrets / "target-t1.txt"
    f.write_text(CREDS, encoding="utf-8")

    outcome = execute_tool("read_secret_ref", {"ref": "target-t1.txt"}, _ctx(secrets))
    assert not outcome.is_error
    assert "email (ada)" in outcome.content
    assert "password (ada)" in outcome.content
    assert "korban@x.com" not in outcome.content, "nilai email tidak boleh muncul"
    assert "SuperSecret123" not in outcome.content, "nilai password tidak boleh muncul"
    assert "jangan-dibaca" not in outcome.content, "nilai field lain tidak boleh muncul"


def test_file_kosong_dan_komentar_diabaikan(tmp_path, secrets):
    f = secrets / "target-t1.txt"
    f.write_text("# catatan\n\npassword=rahasia\n", encoding="utf-8")

    outcome = execute_tool("read_secret_ref", {"ref": "target-t1.txt"}, _ctx(secrets))
    assert not outcome.is_error
    assert "password (ada)" in outcome.content
    assert "rahasia" not in outcome.content
    assert "catatan" not in outcome.content


def test_ref_absolut_dalam_secrets_dibaca(tmp_path, secrets):
    f = secrets / "target-t1.txt"
    f.write_text("password=x\n", encoding="utf-8")

    outcome = execute_tool("read_secret_ref", {"ref": str(f)}, _ctx(secrets))
    assert not outcome.is_error
    assert "password (ada)" in outcome.content


# --- file tidak ada / traversal ------------------------------------------------

def test_file_tidak_ada_mengarahkan_request_gate(tmp_path, secrets):
    outcome = execute_tool("read_secret_ref", {"ref": "tidak-ada.txt"}, _ctx(secrets))
    assert outcome.is_error
    assert "request_gate" in outcome.content


def test_file_tidak_ada_mendaftar_file_tersedia(tmp_path, secrets):
    (secrets / "target-t1.txt").write_text("email=a@b.c\n", encoding="utf-8")
    outcome = execute_tool("read_secret_ref", {"ref": "target-lain.txt"}, _ctx(secrets))
    assert outcome.is_error
    assert "target-t1.txt" in outcome.content


def test_path_traversal_ditolak(tmp_path, secrets):
    luar = tmp_path / "rahasia-luar.txt"
    luar.write_text("password=bocor\n", encoding="utf-8")

    outcome = execute_tool("read_secret_ref", {"ref": "../rahasia-luar.txt"}, _ctx(secrets))
    assert outcome.is_error
    assert "ditolak" in outcome.content
    assert "bocor" not in outcome.content


def test_secrets_dir_belum_ada_error_bersih(tmp_path):
    outcome = execute_tool("read_secret_ref", {"ref": "x.txt"}, _ctx(tmp_path / "kosong"))
    assert outcome.is_error
    assert "request_gate" in outcome.content


# --- registrasi tool & isolasi peran -------------------------------------------

def test_worker_punya_read_secret_ref_verifier_tidak():
    worker_names = {s["function"]["name"] for s in tool_specs("worker")}
    verifier_names = {s["function"]["name"] for s in tool_specs("verifier")}
    assert "read_secret_ref" in worker_names
    assert "read_secret_ref" not in verifier_names


# --- redaksi (aturan keras #6) --------------------------------------------------

def test_redact_menutup_password_email_dan_pasangan():
    assert "SuperSecret123" not in redact_text("password=SuperSecret123")
    assert "korban@x.com" not in redact_text("email=korban@x.com")
    assert "hunter2" not in redact_text("username=admin&password=hunter2")
    # field biasa TIDAK termakan:
    assert "user=guest" in redact_text("user=guest&page=2")


def test_redact_output_file_secret_bila_tertulis_manual():
    leaked = "email=korban@x.com password=SuperSecret123"
    out = redact_text(leaked)
    assert "korban@x.com" not in out and "SuperSecret123" not in out


# --- prompt ----------------------------------------------------------------------

def test_prompt_worker_memuat_instruksi_kredensial():
    p = prompt_mod.render_system_prompt("worker")
    assert "read_secret_ref" in p
    assert "request_gate" in p
    assert "JANGAN mencoba login berulang" in p


def test_prompt_worker_template_memuat_instruksi_kredensial():
    import pathlib
    path = pathlib.Path(prompt_mod.__file__).parent.parent / "orchestrator" / "worker_prompt.md"
    text = path.read_text(encoding="utf-8")
    assert "read_secret_ref" in text
    assert "target_credentials" in text


def test_verifier_prompt_tanpa_read_secret_ref():
    p = prompt_mod.render_system_prompt("verifier")
    assert "read_secret_ref" not in p


# --- email_inbox: parse OTP/link tanpa jaringan ----------------------------------

def _email_ctx(secrets_dir):
    return ToolExecContext(in_scope_hosts=["*.example.com"],
                           executors={}, secrets_dir=str(secrets_dir))


def test_parse_otp_dari_teks_email():
    from controlplane.agent.tools import _parse_otp_code
    assert _parse_otp_code("Kode verifikasi: 482913", 6) == "482913"
    assert _parse_otp_code("Your code is 4 8 2 9 1 3", 6) == "482913"
    assert _parse_otp_code("kode 48-29-13", 6) == "482913"
    assert _parse_otp_code("pin 1234", 4) == "1234"
    assert _parse_otp_code("total 1234567 barang", 6) is None  # 7 digit, bukan OTP 6
    assert _parse_otp_code("tidak ada kode", 6) is None


def test_email_inbox_tanpa_secret_file_error_bersih(tmp_path):
    from controlplane.agent.tools import email_inbox
    ctx = _email_ctx(tmp_path / "kosong")
    outcome = email_inbox({"mode": "list"}, ctx)
    assert outcome.is_error
    assert "email-inbox.txt" in outcome.content


def test_email_inbox_secret_kurang_key_error_bersih(tmp_path):
    from controlplane.agent.tools import email_inbox
    d = tmp_path / "secrets"
    d.mkdir()
    (d / "email-inbox.txt").write_text("imap_user=x@y.z\n", encoding="utf-8")
    outcome = email_inbox({"mode": "list"}, _email_ctx(d))
    assert outcome.is_error
    assert "imap_app_password" in outcome.content


def test_email_inbox_kredensial_tidak_di_output(tmp_path):
    """App password tidak pernah muncul di output tool walau IMAP gagal."""
    from controlplane.agent.tools import email_inbox
    d = tmp_path / "secrets"
    d.mkdir()
    (d / "email-inbox.txt").write_text(
        "imap_user=vgg52564@gmail.com\n"
        "imap_app_password=RAHASIA_APP_PASSWORD\n"
        "imap_host=127.0.0.1\n", encoding="utf-8")
    outcome = email_inbox({"mode": "list", "wait_s": 5}, _email_ctx(d))
    assert outcome.is_error
    assert "RAHASIA_APP_PASSWORD" not in outcome.content
    assert "lgcf" not in outcome.content


def test_verifier_tanpa_email_inbox():
    worker_names = {s["function"]["name"] for s in tool_specs("worker")}
    verifier_names = {s["function"]["name"] for s in tool_specs("verifier")}
    assert "email_inbox" in worker_names
    assert "email_inbox" not in verifier_names


def test_tool_count_10():
    assert len(tool_specs("worker")) == 12


# --- email_alias_create/delete: API ImprovMx -------------------------------------

@pytest.fixture()
def improvmx_secrets(tmp_path):
    d = tmp_path / "secrets"
    d.mkdir()
    (d / "email-inbox.txt").write_text(
        "imap_user=vgg52564@gmail.com\n"
        "imap_app_password=x\n"
        "improvmx_api=sk_TEST_KEY\n"
        "improvmx_domain=storecloud.my.id\n", encoding="utf-8")
    return d


def _capture_api(monkeypatch, status=201, payload=None):
    calls = []

    def fake_call(method, path, api_key, json_body=None):
        calls.append({"method": method, "path": path, "api_key": api_key,
                      "body": json_body})
        return status, payload or {}

    import controlplane.agent.tools as tools_mod
    monkeypatch.setattr(tools_mod, "_improvmx_call", fake_call)
    return calls


def test_alias_create_panggil_api_benar(monkeypatch, improvmx_secrets):
    from controlplane.agent.tools import email_alias_create
    calls = _capture_api(monkeypatch, 201)
    outcome = email_alias_create({"alias": "target-7f3k9a"}, _email_ctx(improvmx_secrets))
    assert not outcome.is_error
    assert len(calls) == 1
    c = calls[0]
    assert c["method"] == "POST"
    assert c["path"] == "/domains/storecloud.my.id/aliases"
    assert c["body"] == {"alias": "target-7f3k9a", "forward": "vgg52564@gmail.com",
                         "notify": False}
    assert "sk_TEST_KEY" not in outcome.content, "api key tidak boleh muncul"
    assert "target-7f3k9a@storecloud.my.id" in outcome.content


def test_alias_create_alias_invalid_ditolak_tanpa_panggil_api(monkeypatch, improvmx_secrets):
    from controlplane.agent.tools import email_alias_create
    calls = _capture_api(monkeypatch)
    for bad in ("../../etc", "a", "ada @disini", "-mulai-strip", "spasi disini"):
        outcome = email_alias_create({"alias": bad}, _email_ctx(improvmx_secrets))
        assert outcome.is_error, f"alias {bad!r} harusnya ditolak"
        assert "tidak sah" in outcome.content
    assert calls == [], "API tidak boleh dipanggil untuk alias invalid"


def test_alias_create_kuota_penuh_pesan_jelas(monkeypatch, improvmx_secrets):
    from controlplane.agent.tools import email_alias_create
    _capture_api(monkeypatch, 402, {"error": "quota exceeded"})
    outcome = email_alias_create({"alias": "target-7f3k9a"}, _email_ctx(improvmx_secrets))
    assert outcome.is_error
    assert "kuota alias penuh" in outcome.content


def test_alias_delete_panggil_api_delete(monkeypatch, improvmx_secrets):
    from controlplane.agent.tools import email_alias_delete
    calls = _capture_api(monkeypatch, 200)
    outcome = email_alias_delete({"alias": "target-7f3k9a"}, _email_ctx(improvmx_secrets))
    assert not outcome.is_error
    assert calls[0]["method"] == "DELETE"
    assert calls[0]["path"] == "/domains/storecloud.my.id/aliases/target-7f3k9a"
    assert "sk_TEST_KEY" not in outcome.content


def test_alias_tanpa_secret_file_error_bersih(tmp_path):
    from controlplane.agent.tools import email_alias_create
    outcome = email_alias_create({"alias": "target-7f3k9a"}, _email_ctx(tmp_path / "kosong"))
    assert outcome.is_error
    assert "email-inbox.txt" in outcome.content


def test_alias_verifier_tidak_punya_tool():
    verifier_names = {s["function"]["name"] for s in tool_specs("verifier")}
    assert "email_alias_create" not in verifier_names
    assert "email_alias_delete" not in verifier_names
