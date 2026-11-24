"""Tes proses M4: T4.3 spawn, T4.5 kill, T4.7 recovery, T4.8 usage.

DoD (06-implementation-plan.md + kontrak task):
- T4.3: ``start_new_session=True`` benar-benar diteruskan ke Popen (diuji
  lewat probe monkeypatch), pid+pgid tersimpan di ``worker_runs``, prompt
  dirender dari DB (D-18), placeholder tersisa menolak spawn, profil per
  peran (F-15) hanya masuk argv Hermes.
- T4.5: kill process group SIGTERM -> grace -> SIGKILL -> reap. Pohon proses
  nyata (anak + cucu) diuji di POSIX; di Windows dev (``os.killpg`` tidak
  ada) yang diuji adalah jalur degradasi yang aman.
- T4.7: run ``running`` jadi ``orphaned``; tepat satu event
  ``orchestrator.recovered``.
- T4.8: file usage yang sama dibaca sekali per siklus.

Tanda platform: tes pohon proses nyata ditandai ``skipif(not has_killpg())``
(Windows dev tidak punya ``os.killpg``); tes degradasi ditandai
``skipif(has_killpg())`` karena di Linux jalur itu tidak pernah dijalankan.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

import controlplane.db.conn as conn_mod
from controlplane.db import migrate as migrate_mod
from controlplane.db.seed import seed_switches
from controlplane.orchestrator import kill as kill_mod
from controlplane.orchestrator import recovery, spawn, usage

POSIX_ONLY = pytest.mark.skipif(
    not kill_mod.has_killpg(),
    reason="butuh os.killpg (POSIX); Windows dev hanya menguji jalur degradasi",
)
WINDOWS_DEGRADED_ONLY = pytest.mark.skipif(
    kill_mod.has_killpg(),
    reason="jalur degradasi Windows tidak berlaku di POSIX (os.killpg ada)",
)


# --- Fixture DB --------------------------------------------------------------

@pytest.fixture()
def db(tmp_path, monkeypatch):
    """DB fresh + switch default + direktori usage sementara."""
    conn_mod.DB_PATH = str(tmp_path / "control_process.db")
    conn_mod._local.con = None
    migrate_mod.migrate()
    seed_switches()

    usage_dir = tmp_path / "usage"
    usage_dir.mkdir()
    monkeypatch.setenv("CP_USAGE_DIR", str(usage_dir))

    def add_target(tid="t1", status="queued", in_scope=None):
        con = conn_mod.get_conn()
        con.execute(
            "INSERT INTO targets (id, program_name, platform, asset_type, primary_host,"
            " in_scope_hosts, status) VALUES (?, 'Program', 'vdp', 'web', 'h.example', ?, ?)",
            (tid, json.dumps(in_scope or ["h.example", "*.example.com"]), status),
        )
        con.commit()
        return con.execute("SELECT * FROM targets WHERE id = ?", (tid,)).fetchone()

    def add_area(target_id="t1", scope="*.example.com", bug_classes=None):
        con = conn_mod.get_conn()
        con.execute(
            "INSERT INTO target_areas (id, target_id, scope, bug_classes)"
            " VALUES (?, ?, ?, ?)",
            (f"{target_id}:{scope}", target_id, scope, json.dumps(bug_classes or ["idor"])),
        )
        con.commit()

    def add_run(run_id="r1", target_id="t1", status="running", pid=None, pgid=None,
                role="worker"):
        con = conn_mod.get_conn()
        con.execute(
            "INSERT INTO worker_runs (id, target_id, role, pid, pgid, status)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (run_id, target_id, role, pid, pgid, status),
        )
        con.commit()

    return {"target": add_target, "area": add_area, "run": add_run,
            "con": conn_mod.get_conn(), "usage_dir": usage_dir}


def _events(con, event_type=None):
    sql = "SELECT * FROM pipeline_events"
    params: tuple = ()
    if event_type:
        sql += " WHERE event_type = ?"
        params = (event_type,)
    return con.execute(sql + " ORDER BY id", params).fetchall()


class FakeProc:
    """Pengganti Popen: mencatat pid, tanpa proses nyata."""

    def __init__(self, pid=4321):
        self.pid = pid
        self.returncode = None
        self.terminated = False

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self.returncode = 0
        return 0

    def terminate(self):
        self.terminated = True
        self.returncode = -15


class PopenProbe:
    """Shim modul subprocess untuk menangkap argv + kwargs Popen."""

    def __init__(self, pid=4321):
        self.calls: list[dict] = []
        self.proc = FakeProc(pid)

    def Popen(self, cmd, **kwargs):
        self.calls.append({"cmd": list(cmd), "kwargs": dict(kwargs)})
        return self.proc


# --- T4.3 spawn ---------------------------------------------------------------

def test_spawn_meneruskan_start_new_session_dan_menyimpan_pgid(db, monkeypatch):
    """Popen dipanggil dengan start_new_session=True dan pid+pgid tersimpan."""
    db["target"]()
    probe = PopenProbe(pid=9876)
    monkeypatch.setattr(spawn, "subprocess", probe)

    result = spawn.spawn_worker("t1", usage_dir=str(db["usage_dir"]))

    assert len(probe.calls) == 1, "Popen harus dipanggil tepat sekali"
    kwargs = probe.calls[0]["kwargs"]
    # Bukti keras #2 / D-01: kwarg benar-benar ada dan bernilai True.
    assert "start_new_session" in kwargs
    assert kwargs["start_new_session"] is True
    assert "preexec_fn" not in kwargs

    row = db["con"].execute(
        "SELECT pid, pgid, status, role FROM worker_runs WHERE id=?", (result["run_id"],)
    ).fetchone()
    assert row["pid"] == 9876
    assert row["pgid"] == 9876, "setsid: pemimpin grup = pid"
    assert row["status"] == "running"
    assert row["role"] == "worker"
    assert result["pgid"] == 9876


def test_spawn_tidak_bisa_dinimpa_pemanggil(db, monkeypatch):
    """popen_kwargs tidak boleh mematikan isolasi process group (aturan keras #2)."""
    db["target"]()
    probe = PopenProbe()
    monkeypatch.setattr(spawn, "subprocess", probe)

    spawn.spawn_worker("t1", usage_dir=str(db["usage_dir"]),
                       popen_kwargs={"start_new_session": False})

    assert probe.calls[0]["kwargs"]["start_new_session"] is True


def test_spawn_render_prompt_dari_db(db, monkeypatch):
    """Prompt dirender dari data DB: target, scope, area (D-18)."""
    db["target"]()
    db["area"](scope="api.example.com", bug_classes=["ssrf", "idor"])
    probe = PopenProbe()
    monkeypatch.setattr(spawn, "subprocess", probe)

    result = spawn.spawn_worker("t1", usage_dir=str(db["usage_dir"]))
    text = Path(result["prompt_path"]).read_text(encoding="utf-8")

    assert "Target: t1" in text
    assert "*.example.com" in text and "h.example" in text
    assert "api.example.com: ssrf, idor" in text
    assert "{" + "target}" not in text  # tidak ada placeholder tersisa


def test_spawn_menolak_placeholder_tersisa(db, monkeypatch, tmp_path):
    """Guard 'ERROR: placeholder left unsubstituted' — tidak ada Popen, tidak ada run."""
    db["target"]()
    probe = PopenProbe()
    monkeypatch.setattr(spawn, "subprocess", probe)
    bad = tmp_path / "bad_prompt.md"
    bad.write_text("Target {target}\nScope {scope}\nAreas {areas}\nSisa {tidak_ada}\n",
                   encoding="utf-8")

    with pytest.raises(ValueError, match="placeholder left unsubstituted"):
        spawn.spawn_worker("t1", usage_dir=str(db["usage_dir"]), template_path=str(bad))

    assert probe.calls == [], "spawn tidak boleh jalan dengan prompt setengah jadi"
    assert db["con"].execute("SELECT COUNT(*) AS n FROM worker_runs").fetchone()["n"] == 0


def test_spawn_memakai_runtime_agent_sendiri(db, monkeypatch):
    """F-18: spawn menjalankan agent loop milik CP, bukan Hermes.

    Kontrak lama (``hermes -p worker1 chat``) sudah dihapus. Yang dijaga sekarang:
    argv menunjuk ``controlplane.agent.loop --run-id``, dan identitas audit tetap
    ``CP_AGENT_ID`` (bukan nama profil).
    """
    db["target"]()
    probe = PopenProbe()
    monkeypatch.setattr(spawn, "subprocess", probe)

    worker = spawn.spawn_worker("t1", role="worker", usage_dir=str(db["usage_dir"]))
    verifier = spawn.spawn_worker("t1", role="verifier", usage_dir=str(db["usage_dir"]))

    for call, result in zip(probe.calls, (worker, verifier)):
        argv = call["cmd"]
        assert argv[1:] == ["-m", "controlplane.agent.loop", "--run-id", result["run_id"]]
        # Tidak ada sisa jalur Hermes di argv.
        joined = " ".join(argv).lower()
        assert "hermes" not in joined
        assert "-p" not in argv and "chat" not in argv

    assert worker["agent_id"] == f"worker-{worker['run_id']}"
    assert verifier["agent_id"] == f"verifier-{verifier['run_id']}"

    # Aturan keras #6: hasil spawn tidak membawa env mentah (memuat token).
    assert "env" not in worker and "env" not in verifier

    rows = db["con"].execute("SELECT role, id FROM worker_runs").fetchall()
    assert {r["role"] for r in rows} == {"worker", "verifier"}


def test_hermes_tidak_lagi_tersedia():
    """Regresi: modul spawn tidak boleh mengekspor jalur Hermes lagi."""
    for attr in ("HERMES_BIN", "profile_for_role", "hermes_command"):
        assert not hasattr(spawn, attr), f"{attr} seharusnya sudah dihapus (F-18)"


def test_agent_command_menunjuk_loop(db):
    cmd = spawn.agent_command("run-abc")
    assert cmd[1:] == ["-m", "controlplane.agent.loop", "--run-id", "run-abc"]


def test_spawn_env_cp_prefix_dan_usage_file(db, monkeypatch):
    """Env CP_* yang diterima child dicek lewat probe (child env asli)."""
    db["target"]()
    probe = PopenProbe()
    monkeypatch.setattr(spawn, "subprocess", probe)

    result = spawn.spawn_worker("t1", usage_dir=str(db["usage_dir"]))
    env = probe.calls[0]["kwargs"]["env"]
    assert env["CP_TARGET_ID"] == "t1"
    assert env["CP_RUN_ID"] == result["run_id"]
    assert env["CP_PROMPT_FILE"] == result["prompt_path"]
    assert env["CP_ROLE"] == "worker"
    assert env["CP_AGENT_ID"] == result["agent_id"]
    # File usage tetap dialokasikan untuk run; agent menulisnya sendiri.
    assert result["usage_file"].endswith(".json")
    assert env["CP_USAGE_FILE"] == result["usage_file"]


def test_spawn_ditolak_saat_kill_switch(db, monkeypatch):
    db["target"]()
    db["con"].execute("UPDATE runtime_switches SET value='1' WHERE key='kill_switch_active'")
    db["con"].commit()
    probe = PopenProbe()
    monkeypatch.setattr(spawn, "subprocess", probe)

    with pytest.raises(RuntimeError, match="kill switch"):
        spawn.spawn_worker("t1", usage_dir=str(db["usage_dir"]))
    assert probe.calls == []


def test_spawn_gagal_popen_menutup_run(db, monkeypatch):
    """Popen gagal -> tidak ada run 'running' yatim yang menahan slot."""
    db["target"]()

    def boom(cmd, **kwargs):
        raise OSError("binary tidak ada")

    monkeypatch.setattr(spawn.subprocess, "Popen", boom)

    with pytest.raises(OSError):
        spawn.spawn_worker("t1", usage_dir=str(db["usage_dir"]))

    row = db["con"].execute("SELECT status, end_reason FROM worker_runs").fetchone()
    assert row["status"] == "failed"
    assert "spawn_failed" in row["end_reason"]


# --- T4.5 kill ----------------------------------------------------------------

def _is_running(pid: int) -> bool:
    """True bila PID ada dan bukan zombie (Linux /proc)."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError:
        return False
    return stat.split(") ", 1)[1].split()[0] != "Z"


@POSIX_ONLY
def test_kill_pohon_anak_cucu_posix(tmp_path):
    """Worker + anak + cucu: setelah killpg tidak ada proses tersisa."""
    pid_file = tmp_path / "grandchild.pid"
    child_code = (
        "import subprocess, sys, time\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        "open(sys.argv[1], 'w').write(str(p.pid))\n"
        "time.sleep(120)\n"
    )
    leader = subprocess.Popen([sys.executable, "-c", child_code, str(pid_file)],
                              start_new_session=True)
    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not (pid_file.exists() and pid_file.read_text()):
            time.sleep(0.05)
        assert pid_file.exists(), "anak tidak sempat menulis pid cucu"
        grandchild = int(pid_file.read_text())
        assert _is_running(leader.pid) and _is_running(grandchild)

        summary = kill_mod.kill_process_group(leader.pid, proc=leader, grace_s=1.0)

        assert summary["ok"] is True
        assert summary["degraded"] is False
        assert "SIGTERM" in summary["signals"]
        assert not _is_running(leader.pid), "pemimpin grup masih hidup"
        assert not _is_running(grandchild), "cucu lolos dari killpg"
    finally:
        if leader.poll() is None:  # pragma: no cover - pembersihan pertahanan
            leader.kill()


@POSIX_ONLY
def test_kill_eskalasi_sigkill_bila_sigterm_diabaikan(tmp_path):
    """Proses yang mengabaikan SIGTERM tetap mati lewat SIGKILL setelah grace."""
    ignore_code = (
        "import os, signal, sys, time\n"
        "open(sys.argv[1], 'w').write(str(os.getpid()))\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "time.sleep(120)\n"
    )
    leader = subprocess.Popen([sys.executable, "-c", ignore_code, str(tmp_path / "ign.pid")],
                              start_new_session=True)
    pid_file = tmp_path / "ign.pid"
    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not (pid_file.exists() and pid_file.read_text()):
            time.sleep(0.05)
        assert pid_file.exists() and pid_file.read_text()

        summary = kill_mod.kill_process_group(leader.pid, proc=leader, grace_s=0.5)

        assert "SIGTERM" in summary["signals"]
        assert "SIGKILL" in summary["signals"], "SIGKILL tidak naik setelah grace habis"
        assert summary["ok"] is True
        assert not _is_running(leader.pid)
    finally:
        if leader.poll() is None:  # pragma: no cover - pembersihan pertahanan
            leader.kill()
            leader.wait()


@POSIX_ONLY
def test_kill_pgid_sudah_mati_aman(tmp_path):
    proc = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
    proc.wait()
    summary = kill_mod.kill_process_group(proc.pid, proc=proc)
    assert summary["ok"] is True
    assert summary["reason"] == "already-dead"


@WINDOWS_DEGRADED_ONLY
def test_kill_degradasi_windows_bersih():
    """Tanpa os.killpg: balik bersih, degraded=True, tidak crash; handle dipakai."""
    proc = FakeProc()
    summary = kill_mod.kill_process_group(4321, proc=proc, grace_s=0.1)
    assert summary["ok"] is True
    assert summary["degraded"] is True
    assert "killpg unavailable" in summary["reason"]
    assert proc.terminated is True  # fallback terminator dipakai, bukan diam saja


@pytest.mark.parametrize("pgid", [None, 0, -1, -4321])
def test_kill_pgid_tidak_valid_tidak_menembak(pgid):
    """pgid 0/negatif bukan sasaran: os.killpg(0) akan mengenai grup sendiri."""
    summary = kill_mod.kill_process_group(pgid)
    assert summary["ok"] is (pgid is None)
    assert summary["signals"] == []
    if pgid is not None:
        assert summary["reason"] == "invalid-pgid"


def test_kill_grace_env(monkeypatch):
    monkeypatch.setenv("CP_KILL_GRACE_S", "1.5")
    assert kill_mod.kill_grace_seconds() == 1.5
    monkeypatch.setenv("CP_KILL_GRACE_S", "bukan-angka")
    assert kill_mod.kill_grace_seconds() == kill_mod.DEFAULT_GRACE_S


# --- T4.7 recovery ------------------------------------------------------------

def test_recovery_mengorphankan_run_dan_satu_event(db):
    """Run running (pgid tidak hidup di platform ini) -> orphaned, satu event."""
    db["target"](status="active")
    db["run"](run_id="r-hantu", pgid=999_999)

    summary = recovery.recover()

    assert summary["orphaned"] == ["r-hantu"]
    row = db["con"].execute(
        "SELECT status, end_reason, ended_at FROM worker_runs WHERE id='r-hantu'").fetchone()
    assert row["status"] == "orphaned"
    assert row["ended_at"] is not None
    events = _events(db["con"], "orchestrator.recovered")
    assert len(events) == 1, "tepat satu event orchestrator.recovered"
    payload = json.loads(events[0]["payload"])
    assert payload["orphaned_count"] == 1
    assert payload["recovered"] == summary["recovered"]


def test_recovery_menghitung_siklus_gagal_target_active(db):
    """Target active tanpa run hidup -> queued, attempt+1, dihitung gagal."""
    db["target"](status="active")
    summary = recovery.recover()
    assert summary["failed_cycles"] == 1
    row = db["con"].execute("SELECT status, attempt_count FROM targets WHERE id='t1'").fetchone()
    assert row["status"] == "queued"
    assert row["attempt_count"] == 1


def test_recovery_menghitung_semua_target_active_yang_kehilangan_run(db):
    """Semua run `running` di-orphan lebih dulu, jadi setiap target active

    yang tersisa tanpa run hidup dihitung sebagai satu siklus gagal.
    """
    db["target"]("t1", status="active")
    db["target"]("t2", status="active")
    db["run"](run_id="r1", target_id="t1", pgid=999_999)   # akan di-orphan
    summary = recovery.recover()
    assert summary["failed_cycles"] == 2
    statuses = {r["id"]: r["status"] for r in db["con"].execute("SELECT id, status FROM targets")}
    assert statuses == {"t1": "queued", "t2": "queued"}


def test_recovery_memanggil_killpg_bila_grup_hidup(db, monkeypatch):
    """Cabang 'grup masih hidup' benar-benar memanggil killpg (bukan hanya menandai)."""
    db["target"](status="active")
    db["run"](run_id="r-hidup", pgid=1234)
    calls: list[int] = []
    monkeypatch.setattr(kill_mod, "group_alive", lambda pgid: pgid == 1234)
    monkeypatch.setattr(kill_mod, "kill_process_group",
                        lambda pgid, *a, **kw: calls.append(pgid) or {"ok": True})

    recovery.recover()

    assert calls == [1234]
    row = db["con"].execute("SELECT status, end_reason FROM worker_runs WHERE id='r-hidup'").fetchone()
    assert row["status"] == "orphaned"
    assert "group killed" in row["end_reason"]


def test_recovery_tanpa_keadaan_kotor_tetap_satu_event(db):
    summary = recovery.recover()
    assert summary == {"orphaned": [], "failed_cycles": 0, "recovered": 0}
    assert len(_events(db["con"], "orchestrator.recovered")) == 1


@POSIX_ONLY
@pytest.mark.skipif(not shutil.which("setsid"), reason="butuh util-linux `setsid`")
def test_recovery_membunuh_proses_nyata_posix(db, tmp_path):
    """Proses nyata yang masih hidup saat startup benar-benar dimatikan.

    Proses dijalankan lewat ``setsid`` sehingga BUKAN anak proses tes —
    meniru keadaan sebenarnya saat orchestrator restart (worker lama tidak
    lagi menjadi child-nya, jadi tidak ada ``proc`` handle untuk di-reap).
    """
    pid_file = tmp_path / "detached.pid"
    launcher = subprocess.run(
        ["setsid", "--fork", sys.executable, "-c",
         "import os, sys, time; open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(120)",
         str(pid_file)],
        check=True, timeout=15,
    )
    assert launcher.returncode == 0

    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and not (pid_file.exists() and pid_file.read_text()):
        time.sleep(0.05)
    assert pid_file.exists() and pid_file.read_text(), "proses detached tidak sempat menulis pid"
    detached_pid = int(pid_file.read_text())

    try:
        assert _is_running(detached_pid)
        db["target"](status="active")
        db["run"](run_id="r-nyata", pgid=detached_pid)
        db["con"].execute("UPDATE worker_runs SET pid=? WHERE id='r-nyata'", (detached_pid,))
        db["con"].commit()

        summary = recovery.recover()

        assert summary["orphaned"] == ["r-nyata"]
        assert not _is_running(detached_pid), "proses detached masih hidup setelah recovery"
        row = db["con"].execute("SELECT status, end_reason FROM worker_runs WHERE id='r-nyata'").fetchone()
        assert row["status"] == "orphaned"
        assert "group killed" in row["end_reason"]
    finally:
        try:
            os.killpg(detached_pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):  # pragma: no cover
            pass


# --- T4.8 usage ---------------------------------------------------------------

def test_usage_file_yang_sama_dibaca_sekali_per_siklus(db):
    """Dua panggilan dalam satu siklus -> satu batch, satu event."""
    usage.start_cycle()
    path = db["usage_dir"] / "usage.jsonl"
    path.write_text(
        json.dumps({"provider": "9router", "tokens_in": 10, "tokens_out": 5, "requests": 1}) + "\n"
        + json.dumps({"provider": "9router", "tokens_in": 3, "tokens_out": 2, "requests": 1}) + "\n",
        encoding="utf-8")

    first = usage.record_usage(str(path))
    second = usage.record_usage(str(path))

    assert first["reported"] is True and first["rows"] == 2
    assert second["reported"] is False
    assert second["reason"] == "already-read-this-cycle"
    rows = db["con"].execute(
        "SELECT provider, SUM(tokens_in) AS tin, SUM(tokens_out) AS tout, SUM(requests) AS req"
        " FROM usage_counters GROUP BY provider").fetchall()
    assert len(rows) == 1
    assert (rows[0]["provider"], rows[0]["tin"], rows[0]["tout"], rows[0]["req"]) == ("9router", 13, 7, 2)
    assert len(_events(db["con"], "usage.reported")) == 1


def test_usage_siklus_baru_boleh_baca_lagi(db):
    usage.start_cycle()
    path = db["usage_dir"] / "usage.json"
    path.write_text(json.dumps({"provider": "gw", "tokens_in": 1, "tokens_out": 1, "requests": 1}),
                    encoding="utf-8")
    assert usage.record_usage(str(path))["reported"] is True
    assert not path.exists(), "file dihapus setelah dibaca"

    usage.start_cycle()  # siklus berikutnya
    path.write_text(json.dumps({"provider": "gw", "tokens_in": 2, "tokens_out": 2, "requests": 1}),
                    encoding="utf-8")
    assert usage.record_usage(str(path))["reported"] is True
    assert db["con"].execute("SELECT COUNT(*) AS n FROM usage_counters").fetchone()["n"] == 2
    assert len(_events(db["con"], "usage.reported")) == 2


def test_usage_json_objek_dan_array(db):
    usage.start_cycle()
    obj = db["usage_dir"] / "satu.json"
    obj.write_text(json.dumps({"provider": "p", "input_tokens": 4, "output_tokens": 6,
                               "request_count": 2}), encoding="utf-8")
    arr = db["usage_dir"] / "banyak.json"
    arr.write_text(json.dumps([{"provider": "q", "tokens_in": 1, "tokens_out": 1, "requests": 1}])
                   + "\n", encoding="utf-8")

    assert usage.record_usage(str(obj))["rows"] == 1
    assert usage.record_usage(str(arr))["rows"] == 1
    rows = {r["provider"]: r for r in db["con"].execute("SELECT * FROM usage_counters")}
    assert rows["p"]["tokens_in"] == 4 and rows["p"]["tokens_out"] == 6 and rows["p"]["requests"] == 2
    assert rows["q"]["tokens_in"] == 1


def test_usage_file_hilang_tanpa_event(db):
    usage.start_cycle()
    result = usage.record_usage(str(db["usage_dir"] / "tidak-ada.json"))
    assert result == {"rows": 0, "reported": False,
                      "file": str(db["usage_dir"] / "tidak-ada.json"), "reason": "no-file"}
    assert _events(db["con"], "usage.reported") == []


def test_usage_file_rusak_tidak_dihapus_dan_dicoba_lagi(db):
    usage.start_cycle()
    path = db["usage_dir"] / "rusak.json"
    path.write_text('{"provider": "p", "tokens_in":', encoding="utf-8")

    broken = usage.record_usage(str(path))
    assert broken["reported"] is False
    assert "parse-error" in broken["reason"]
    assert path.exists(), "file rusak tidak boleh dihapus"

    path.write_text(json.dumps({"provider": "p", "tokens_in": 1, "tokens_out": 1,
                                "requests": 1}), encoding="utf-8")
    assert usage.record_usage(str(path))["reported"] is True


def test_usage_nilai_negatif_dan_non_numerik_dinormalkan(db):
    usage.start_cycle()
    path = db["usage_dir"] / "aneh.json"
    path.write_text(json.dumps({"provider": "p", "tokens_in": -5, "tokens_out": "bukan-angka"}),
                    encoding="utf-8")
    usage.record_usage(str(path))
    row = db["con"].execute("SELECT * FROM usage_counters").fetchone()
    assert row["tokens_in"] == 0 and row["tokens_out"] == 0 and row["requests"] == 0


# --- TN0.8 snapshot provider/model saat spawn ---------------------------------

def _seed_role(con, role="worker", provider_id="p1", model="m-alpha",
               temperature=0.2, max_steps=60, base_url="http://127.0.0.1:9/v1"):
    con.execute("INSERT INTO model_providers (id, name, base_url, api_key_ref)"
                " VALUES (?, ?, ?, ?)"
                " ON CONFLICT(id) DO UPDATE SET base_url=excluded.base_url,"
                " api_key_ref=excluded.api_key_ref",
                (provider_id, f"prov-{provider_id}", base_url,
                 f"/secrets/provider-{provider_id}.key"))
    con.execute("INSERT INTO role_settings (role, provider_id, model_id, temperature, max_steps)"
                " VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT(role) DO UPDATE SET provider_id=excluded.provider_id,"
                " model_id=excluded.model_id, temperature=excluded.temperature,"
                " max_steps=excluded.max_steps",
                (role, provider_id, model, temperature, max_steps))
    con.commit()


def test_spawn_menulis_snapshot_provider_model_agent_config(db, monkeypatch):
    db["target"]()
    _seed_role(db["con"], role="worker")
    probe = PopenProbe()
    monkeypatch.setattr(spawn, "subprocess", probe)

    result = spawn.spawn_worker("t1", usage_dir=str(db["usage_dir"]))
    row = db["con"].execute(
        "SELECT provider_id, model_id, agent_config FROM worker_runs WHERE id=?",
        (result["run_id"],)).fetchone()

    assert row["provider_id"] == "p1"
    assert row["model_id"] == "m-alpha"
    cfg = json.loads(row["agent_config"])
    assert cfg["provider_name"] == "prov-p1"
    assert cfg["model_id"] == "m-alpha"
    assert cfg["temperature"] == 0.2
    assert cfg["max_steps"] == 60
    assert cfg["mode"] == "worker"
    assert cfg["prompt_version"] == "v1"


def test_spawn_tanpa_role_settings_snapshot_null(db, monkeypatch):
    """Role belum diset: run tetap boleh spawn, snapshot NULL (bukan rahasia kosong)."""
    db["target"]()
    probe = PopenProbe()
    monkeypatch.setattr(spawn, "subprocess", probe)

    result = spawn.spawn_worker("t1", usage_dir=str(db["usage_dir"]))
    row = db["con"].execute(
        "SELECT provider_id, model_id, agent_config FROM worker_runs WHERE id=?",
        (result["run_id"],)).fetchone()
    assert row["provider_id"] is None
    assert row["model_id"] is None
    assert row["agent_config"] is None


def test_spawn_snapshot_tidak_memuat_rahasia(db, monkeypatch):
    """Aturan keras #6: agent_config TIDAK memuat api_key_ref/key apa pun."""
    db["target"]()
    _seed_role(db["con"], role="worker")
    # simpan key nyata di file agar string-nya bisa dicari di DB
    db["con"].execute("UPDATE model_providers SET api_key_ref='/secrets/provider-p1.key'"
                      " WHERE id='p1'")
    db["con"].commit()
    probe = PopenProbe()
    monkeypatch.setattr(spawn, "subprocess", probe)

    result = spawn.spawn_worker("t1", usage_dir=str(db["usage_dir"]))
    raw = db["con"].execute("SELECT agent_config FROM worker_runs WHERE id=?",
                            (result["run_id"],)).fetchone()["agent_config"]
    assert "api_key_ref" not in raw
    assert "api_key" not in raw
    assert "/secrets/" not in raw
    assert "Bearer" not in raw


def test_spawn_snapshot_verifier_memakai_role_settings_verifier(db, monkeypatch):
    db["target"]()
    _seed_role(db["con"], role="verifier", provider_id="p2", model="m-verif")
    probe = PopenProbe()
    monkeypatch.setattr(spawn, "subprocess", probe)

    result = spawn.spawn_worker("t1", role="verifier", usage_dir=str(db["usage_dir"]))
    row = db["con"].execute("SELECT provider_id, model_id, agent_config FROM worker_runs"
                            " WHERE id=?", (result["run_id"],)).fetchone()
    assert row["provider_id"] == "p2"
    assert row["model_id"] == "m-verif"
    assert json.loads(row["agent_config"])["mode"] == "verifier"


def test_perubahan_role_settings_tidak_mengubah_run_lama(db, monkeypatch):
    """Snapshot dibekukan saat spawn; setting baru hanya untuk run berikutnya."""
    db["target"]()
    _seed_role(db["con"], role="worker", model="m-lama")
    probe = PopenProbe()
    monkeypatch.setattr(spawn, "subprocess", probe)
    first = spawn.spawn_worker("t1", usage_dir=str(db["usage_dir"]))

    _seed_role(db["con"], role="worker", provider_id="p1", model="m-baru")
    second = spawn.spawn_worker("t1", usage_dir=str(db["usage_dir"]))

    def snapshot(run_id):
        return db["con"].execute(
            "SELECT provider_id, model_id, agent_config FROM worker_runs WHERE id=?",
            (run_id,)).fetchone()

    assert snapshot(first["run_id"])["model_id"] == "m-lama"
    assert snapshot(second["run_id"])["model_id"] == "m-baru"


def test_load_agent_snapshot_guard_menolak_rahasia():
    """Guard internal: konfigurasi yang memuat key ditolak sebelum masuk DB."""
    with pytest.raises(ValueError, match="terlarang"):
        spawn._assert_no_secrets({"api_key": "sk-rahasia-uji-123"})
    with pytest.raises(ValueError, match="rahasia"):
        spawn._assert_no_secrets({"base_url": "http://x?k=sk-abcdefghijklmnopqrstuvwxyz"})
    with pytest.raises(ValueError, match="rahasia"):
        spawn._assert_no_secrets({"provider_name": "Bearer abcdefghijklmnop"})
    # nama provider yang kebetulan memuat kata 'api_key' sebagai substring TIDAK ditolak
    spawn._assert_no_secrets({"provider_name": "api_key-test", "model_id": "m"})
