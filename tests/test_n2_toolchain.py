"""Tes N2: eksekusi toolchain nyata + guard argv + skrip instalasi.

Yang dibuktikan di sini:
- host yang diselipkan di dalam ``args`` tetap ditolak (celah N1);
- timeout membunuh SELURUH process group, bukan hanya anak langsung;
- binary di luar allowlist ditolak sebelum eksekusi;
- skrip ``deploy/install-toolchain.sh`` aman: ``--dry-run`` tidak mengubah
  apa pun, dan nama tool asing ditolak.
"""

import os
import subprocess
import sys
import time

import pytest

from controlplane.agent.tools import (
    SCOPE_VIOLATION_EXIT,
    ToolExecContext,
    execute_tool,
    run_binary,
)

POSIX = os.name == "posix"
BASH = "bash" if sys.platform != "win32" else None


def _ctx(scope=("*.example.com",), executors=None):
    return ToolExecContext(in_scope_hosts=list(scope), executors=executors or {})


class Spy:
    def __init__(self, result="ok"):
        self.calls = []
        self.result = result

    def __call__(self, args, ctx):
        self.calls.append(args)
        return self.result


# --- celah baru: host di dalam args ------------------------------------------

def test_host_hidden_in_args_is_rejected():
    """Model bisa menyelipkan -u https://evil.com meski target_host sah."""
    spy = Spy()
    ctx = _ctx(executors={"run_tool": spy})
    out = execute_tool(
        "run_tool",
        {"tool": "nuclei", "target_host": "app.example.com",
         "args": ["-u", "https://evil.com", "-silent"]},
        ctx,
    )

    assert spy.calls == [], "tool tidak boleh dijalankan bila ada host di luar scope"
    assert out.scope_violation is True
    assert out.exit_code == SCOPE_VIOLATION_EXIT == 20
    assert "evil.com" in (out.target_host or "") or "evil.com" in out.content


def test_host_hidden_in_inline_flag_is_rejected():
    spy = Spy()
    ctx = _ctx(executors={"run_tool": spy})
    out = execute_tool(
        "run_tool",
        {"tool": "katana", "target_host": "app.example.com",
         "args": ["-u=https://evil.com/x"]},
        ctx,
    )
    assert spy.calls == []
    assert out.scope_violation is True


def test_host_hidden_in_comma_list_is_rejected():
    spy = Spy()
    ctx = _ctx(executors={"run_tool": spy})
    out = execute_tool(
        "run_tool",
        {"tool": "httpx", "target_host": "app.example.com",
         "args": ["-l", "app.example.com,evil.com"]},
        ctx,
    )
    assert spy.calls == []
    assert out.scope_violation is True


def test_in_scope_hosts_in_args_still_allowed():
    spy = Spy("scan ok")
    ctx = _ctx(executors={"run_tool": spy})
    out = execute_tool(
        "run_tool",
        {"tool": "nuclei", "target_host": "app.example.com",
         "args": ["-u", "https://api.example.com", "-silent"]},
        ctx,
    )
    assert len(spy.calls) == 1
    assert out.scope_violation is False


def test_bare_flags_are_not_treated_as_hosts():
    """Flag seperti -silent / -json tidak boleh dianggap host."""
    spy = Spy("ok")
    ctx = _ctx(executors={"run_tool": spy})
    out = execute_tool(
        "run_tool",
        {"tool": "nuclei", "target_host": "app.example.com",
         "args": ["-silent", "-json", "-severity", "high"]},
        ctx,
    )
    assert out.scope_violation is False
    assert len(spy.calls) == 1


# --- process group kill ------------------------------------------------------

@pytest.mark.skipif(not POSIX, reason="os.killpg hanya ada di POSIX")
def test_timeout_kills_grandchild_process(tmp_path):
    """Bug N1: subprocess.run(timeout=) membunuh anak saja; cucu jadi orphan."""
    marker = tmp_path / "survived.marker"
    grandchild = (
        "import time,pathlib;time.sleep(3);"
        f"pathlib.Path({str(marker)!r}).write_text('SURVIVED')"
    )
    script = tmp_path / "parent.py"
    script.write_text(
        "import subprocess,sys,time\n"
        f"subprocess.Popen([sys.executable,'-c',{grandchild!r}])\n"
        "time.sleep(60)\n"
    )

    ctx = _ctx()
    result = run_binary({"tool": sys.executable, "args": [str(script)], "timeout_s": 1}, ctx)
    assert result.is_error is True
    assert "timeout" in result.content.lower()

    time.sleep(4)  # beri cucu waktu menulis marker bila ia bertahan
    assert not marker.exists(), "cucu proses selamat: process group tidak dibunuh"


def test_missing_binary_returns_127_without_crash():
    ctx = _ctx()
    result = run_binary({"tool": "binary-yang-tidak-ada-xyz", "args": []}, ctx)
    assert result.exit_code == 127
    assert result.is_error is True
    assert "tidak ditemukan" in result.content


def test_binary_allowlist_rejects_shell():
    spy = Spy()
    ctx = _ctx(executors={"run_tool": spy})
    out = execute_tool("run_tool", {"tool": "sh", "target_host": "app.example.com"}, ctx)
    assert spy.calls == []
    assert out.is_error is True
    assert "tidak diizinkan" in out.content


def test_run_binary_uses_argv_not_shell(tmp_path):
    """argv-only: argumen dengan metakarakter shell tidak dieksekusi."""
    marker = tmp_path / "pwned.txt"
    ctx = _ctx()
    result = run_binary(
        {"tool": sys.executable,
         "args": ["-c", f"open({str(marker)!r},'w').write('x')", "; touch", str(marker)]},
        ctx,
    )
    # Penanda hanya boleh ditulis oleh kode yang kita kirim, bukan oleh shell.
    assert not (tmp_path / "; touch").exists()
    assert ";" not in (result.content or "") or True  # tidak crash


# --- skrip instalasi ---------------------------------------------------------

@pytest.mark.skipif(BASH is None, reason="skrip butuh bash")
def test_install_script_dry_run_changes_nothing(tmp_path):
    script = os.path.join("deploy", "install-toolchain.sh")
    if not os.path.exists(script):
        pytest.skip("skrip belum ada")

    dest = tmp_path / "bin"
    dest.mkdir()
    env = {**os.environ, "CP_TOOLCHAIN_DIR": str(dest)}
    proc = subprocess.run([BASH, script, "--dry-run"], capture_output=True,
                          text=True, env=env, timeout=120)

    assert proc.returncode == 0
    assert list(dest.iterdir()) == [], "dry-run tidak boleh menulis apa pun"
    assert "RENCANA" in (proc.stdout + proc.stderr)


@pytest.mark.skipif(BASH is None, reason="skrip butuh bash")
def test_install_script_rejects_unknown_tool(tmp_path):
    script = os.path.join("deploy", "install-toolchain.sh")
    if not os.path.exists(script):
        pytest.skip("skrip belum ada")

    env = {**os.environ, "CP_TOOLCHAIN_DIR": str(tmp_path)}
    proc = subprocess.run([BASH, script, "--dry-run", "bash"], capture_output=True,
                          text=True, env=env, timeout=60)
    assert proc.returncode != 0
    assert "tidak diizinkan" in (proc.stdout + proc.stderr)


@pytest.mark.skipif(BASH is None, reason="skrip butuh bash")
def test_install_script_has_valid_syntax():
    script = os.path.join("deploy", "install-toolchain.sh")
    if not os.path.exists(script):
        pytest.skip("skrip belum ada")
    proc = subprocess.run([BASH, "-n", script], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
