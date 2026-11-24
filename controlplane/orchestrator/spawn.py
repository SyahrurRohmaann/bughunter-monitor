"""Spawn worker/verifier (T4.3, ADD 7.1/7.2, D-01, D-18, F-15).

Kontrak:
- ``Popen(..., start_new_session=True)`` — setsid, sehingga pid == pgid dan
  pematian lewat ``os.killpg(pgid, ...)`` berlaku (aturan keras #2, D-01).
- Row ``worker_runs`` (status='running') disisipkan SEBELUM spawn; pid+pgid
  ditulis balik sesaat setelah Popen balik.
- Prompt dirender dari DB (D-18) lewat :func:`render_prompt`; bila ada
  placeholder tersisa, spawn DITOLAK sebelum proses dijalankan (mirip guard
  warisan "ERROR: placeholder left unsubstituted", OQ-1).
- Profil Hermes per peran (F-15/OQ-4): ``worker1`` / ``ahmed`` via
  ``CP_WORKER_PROFILE`` / ``CP_VERIFIER_PROFILE``. Nama profil hanya masuk
  ke argv Hermes, TIDAK pernah ke ``worker_runs`` maupun ``CP_AGENT_ID``.
- Tidak ada rahasia di env di luar kontrak, tidak ada rahasia di log
  (aturan keras #6).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import uuid

from controlplane.db.conn import get_conn, now_utc
from controlplane.db.queries import get_target, insert_event
from controlplane.db.seed import get_switches
from controlplane.orchestrator.usage import DEFAULT_USAGE_DIR

DEFAULT_WORKER_PROFILE = "worker1"
DEFAULT_VERIFIER_PROFILE = "ahmed"

_PLACEHOLDER_RE = re.compile(r"\{[a-z_]+\}")

# Placeholder yang wajib terganti; bila ada yang tersisa -> tolak spawn.
UNSUBSTITUTED_GUARD = "ERROR: placeholder left unsubstituted"

HERMES_BIN = os.environ.get("CP_HERMES_BIN", "/opt/hermes/bin/hermes")


def profile_for_role(role: str) -> str:
    """Profil Hermes per peran (F-15). worker -> CP_WORKER_PROFILE, verifier -> CP_VERIFIER_PROFILE."""
    if role == "verifier":
        return os.environ.get("CP_VERIFIER_PROFILE", DEFAULT_VERIFIER_PROFILE)
    return os.environ.get("CP_WORKER_PROFILE", DEFAULT_WORKER_PROFILE)


def render_prompt(target_row, areas: list[dict], template_path: str | None = None) -> str:
    """Render worker_prompt.md dari data DB (D-18).

    Placeholder: ``{target}``, ``{scope}``, ``{areas}`` (OQ-1).
    Return teks terender; bila ada placeholder tersisa, raise ValueError
    dengan pesan guard (spawn tidak boleh jalan dengan prompt setengah jadi).
    """
    template_path = template_path or os.path.join(os.path.dirname(__file__), "worker_prompt.md")
    with open(template_path, encoding="utf-8") as fh:
        template = fh.read()

    target = target_row["id"] if target_row is not None else "<no-target>"
    hosts = target_row["in_scope_hosts"] if target_row is not None else "[]"
    if isinstance(hosts, str):
        try:
            hosts = json.loads(hosts)
        except (ValueError, TypeError):
            hosts = [hosts]
    scope = "\n".join(str(h) for h in hosts) if isinstance(hosts, (list, tuple)) else str(hosts)

    area_lines = [f"- {a['scope']}: {', '.join(a.get('bug_classes', []) or [])}" for a in areas]
    areas_text = "\n".join(area_lines) if area_lines else "(belum ada area)"

    rendered = (
        template
        .replace("{target}", target)
        .replace("{scope}", scope)
        .replace("{areas}", areas_text)
    )
    leftover = _PLACEHOLDER_RE.search(rendered)
    if leftover:
        raise ValueError(f"{UNSUBSTITUTED_GUARD}: {leftover.group(0)}")
    return rendered


def build_env(target_id: str, run_id: str, role: str, prompt_path: str,
              usage_file: str | None = None) -> dict[str, str]:
    """Env CP_* untuk child (ADD 7.2). Profil Hermes TIDAK dikirim sebagai identitas (F-15)."""
    env = os.environ.copy()
    env.update({
        "CP_API_URL": os.environ.get("CP_API_URL", "http://127.0.0.1:8791"),
        "CP_WORKER_TOKEN": os.environ.get("CP_WORKER_TOKEN", ""),
        "CP_TARGET_ID": target_id,
        "CP_RUN_ID": run_id,
        "CP_AGENT_ID": f"{role}-{run_id}",   # identitas audit, bukan nama profil (F-15)
        "CP_ROLE": role,
        "CP_PROMPT_FILE": prompt_path,
    })
    if usage_file:
        env["CP_USAGE_FILE"] = usage_file
    return env


def hermes_command(profile: str, prompt_path: str, run_budget_s: int = 900,
                   usage_file: str | None = None) -> list[str]:
    """Argv hermes one-shot (V-02, D-10, D-21).

    Prompt CP via ``--query-file`` (aman dari shell-escape). Profil Hermes
    memakai flag global ``-p <profil>`` SEBELUM subcommand ``chat`` — bentuk
    yang terbukti di produksi lama (``hermes -p worker1 chat --query-file ...``).
    """
    cmd = [
        HERMES_BIN, "-p", profile, "chat",
        "--query-file", prompt_path,
        "--oneshot",
        "--run-budget", str(run_budget_s),
        "--format", "stream-json",
    ]
    if usage_file:
        cmd += ["--usage-file", usage_file]
    return cmd


def spawn_worker(target_id: str, role: str = "worker",
                 run_budget_s: int = 900, extra_env: dict[str, str] | None = None,
                 prompt_path: str | None = None, usage_dir: str | None = None,
                 popen_kwargs: dict | None = None,
                 template_path: str | None = None) -> dict:
    """Spawn satu run. Return dict {run_id, pid, pgid, proc, prompt_path, usage_file}.

    Urutan (ADD 7.1): render prompt (tolak bila placeholder tersisa) ->
    INSERT worker_runs -> Popen(start_new_session=True) -> UPDATE pid/pgid
    -> event task.started. Bila Popen gagal, row run ditutup `failed` dan
    pengecualian diteruskan (tidak ada run `running` yatim).
    """
    if get_switches().get("kill_switch_active") == "1":
        raise RuntimeError("kill switch aktif: spawn ditolak")

    con = get_conn()
    target_row = get_target(con, target_id)
    if target_row is None:
        raise ValueError(f"target tidak ada: {target_id}")

    areas = [dict(r) for r in con.execute(
        "SELECT scope, bug_classes FROM target_areas WHERE target_id = ? ORDER BY id",
        (target_id,))]
    for a in areas:
        a["bug_classes"] = json.loads(a["bug_classes"])
    rendered = render_prompt(target_row, areas, template_path)  # guard placeholder (D-18)

    run_id = str(uuid.uuid4())
    base = usage_dir or os.environ.get("CP_USAGE_DIR", DEFAULT_USAGE_DIR)
    prompt_path = prompt_path or os.path.join(base, f"cp-prompt-{run_id}.md")
    usage_file = os.path.join(base, f"cp-usage-{run_id}.json")
    os.makedirs(base, exist_ok=True)
    with open(prompt_path, "w", encoding="utf-8") as fh:
        fh.write(rendered)

    con.execute(
        "INSERT INTO worker_runs (id, target_id, role, status, started_at)"
        " VALUES (?, ?, ?, 'running', ?)",
        (run_id, target_id, role, now_utc()),
    )
    con.commit()

    profile = profile_for_role(role)
    env = build_env(target_id, run_id, role, prompt_path, usage_file)
    if extra_env:
        env.update(extra_env)

    cmd = hermes_command(profile, prompt_path, run_budget_s, usage_file)
    kwargs = {"start_new_session": True, "env": env}
    if popen_kwargs:
        kwargs.update(popen_kwargs)
    # Hard rule #2: process-group isolation tidak boleh ditimpa pemanggil.
    kwargs["start_new_session"] = True

    try:
        proc = subprocess.Popen(cmd, **kwargs)  # hard rule #2: start_new_session=True
    except OSError as exc:
        con.execute("UPDATE worker_runs SET status='failed', ended_at=?, end_reason=? WHERE id=?",
                    (now_utc(), f"spawn_failed: {exc.__class__.__name__}", run_id))
        con.commit()
        raise
    pgid = proc.pid  # setsid: pemimpin grup = pid

    con.execute("UPDATE worker_runs SET pid=?, pgid=? WHERE id=?", (proc.pid, pgid, run_id))
    insert_event(con, agent_id=env["CP_AGENT_ID"], event_type="task.started", severity="info",
                 payload={"target_id": target_id, "run_id": run_id, "role": role,
                          "pid": proc.pid, "pgid": pgid},
                 target_id=target_id, run_id=run_id)
    con.commit()

    return {"run_id": run_id, "pid": proc.pid, "pgid": pgid, "proc": proc,
            "prompt_path": prompt_path, "usage_file": usage_file,
            # `env` sengaja TIDAK dikembalikan: nilainya memuat CP_WORKER_TOKEN
            # (aturan keras #6 — hasil fungsi ini boleh masuk log).
            "agent_id": env["CP_AGENT_ID"],
            "cmd": cmd, "profile": profile}
