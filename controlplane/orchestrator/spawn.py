"""Spawn worker/verifier (T4.3, D-01, D-18; N1 menggantikan runtime Hermes, F-18).

Kontrak:
- ``Popen(..., start_new_session=True)`` — setsid, sehingga pid == pgid dan
  pematian lewat ``os.killpg(pgid, ...)`` berlaku (aturan keras #2, D-01).
- Row ``worker_runs`` (status='running') disisipkan SEBELUM spawn; pid+pgid
  ditulis balik sesaat setelah Popen balik.
- Prompt dirender dari DB (D-18) lewat :func:`render_prompt`; bila ada
  placeholder tersisa, spawn DITOLAK sebelum proses dijalankan.
- Runtime = agent loop milik CP sendiri (``python -m controlplane.agent.loop``).
  Hermes dan profil ``-p`` sudah dihapus (F-18); tidak ada jalur yang memakainya.
- Konfigurasi model dibekukan ke run saat spawn (TN0.8): perubahan
  ``role_settings`` hanya berlaku untuk run berikutnya.
- Tidak ada rahasia di env di luar kontrak, tidak ada rahasia di log
  (aturan keras #6): API key dibaca agent dari file, tidak lewat env.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import uuid

from controlplane.db.conn import get_conn, now_utc
from controlplane.db.queries import get_target, insert_event
from controlplane.db.seed import get_switches
from controlplane.orchestrator.usage import DEFAULT_USAGE_DIR

DEFAULT_PROMPT_VERSION = "v1"

_PLACEHOLDER_RE = re.compile(r"\{[a-z_]+\}")

# Placeholder yang wajib terganti; bila ada yang tersisa -> tolak spawn.
UNSUBSTITUTED_GUARD = "ERROR: placeholder left unsubstituted"


def agent_command(run_id: str) -> list[str]:
    """Argv runtime agent (menggantikan ``hermes chat``)."""
    return [sys.executable, "-m", "controlplane.agent.loop", "--run-id", run_id]


def render_prompt(target_row, areas: list[dict], template_path: str | None = None,
                  *, role: str = "worker", findings: list[dict] | None = None) -> str:
    """Render worker_prompt.md / verifier_prompt.md dari data DB (D-18, N3).

    Placeholder: ``{target}``, ``{scope}``, ``{areas}`` (OQ-1), dan ``{findings}``
    (khusus verifier). Pilihan template menurut ``role``; ``template_path``
    eksplisit menimpa keduanya.
    Return teks terender; bila ada placeholder tersisa, raise ValueError
    dengan pesan guard (spawn tidak boleh jalan dengan prompt setengah jadi).
    """
    if template_path is None:
        name = "verifier_prompt.md" if role == "verifier" else "worker_prompt.md"
        template_path = os.path.join(os.path.dirname(__file__), name)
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

    finding_lines = [
        f"- {f['id']} [{f['status']}] {f['title']} ({f['bug_class']}/{f['severity']})"
        for f in (findings or [])
    ]
    findings_text = "\n".join(finding_lines) if finding_lines else "(belum ada finding draft)"

    rendered = (
        template
        .replace("{target}", target)
        .replace("{scope}", scope)
        .replace("{areas}", areas_text)
        .replace("{findings}", findings_text)
        .replace("{intel}", _intel_text(target_row, role))
    )
    leftover = _PLACEHOLDER_RE.search(rendered)
    if leftover:
        raise ValueError(f"{UNSUBSTITUTED_GUARD}: {leftover.group(0)}")
    return rendered


def _intel_text(target_row, role: str) -> str:
    """Blok intel target untuk template; worker saja, verifier tidak berlaku."""
    if role != "worker" or target_row is None:
        return "(tidak berlaku)"
    from controlplane.agent.prompt import build_intel_block
    try:
        return build_intel_block(get_conn(), str(target_row["id"]))
    except Exception:
        return "(belum ada intel discovery untuk target ini)"


def load_agent_snapshot(role: str, settings_role: str | None = None) -> dict:
    """Snapshot konfigurasi provider/model untuk run (TN0.8, 03 §2).

    Dibaca dari ``role_settings`` + ``model_providers`` SEKALI saat spawn, lalu
    dibekukan ke ``worker_runs``. Mengubah role_settings setelahnya tidak
    mengubah run ini (hanya run berikutnya).

    Return ``{"provider_id", "model_id", "agent_config": dict|None}``.
    ``agent_config`` **tidak pernah** memuat ``api_key_ref`` maupun key
    (aturan keras #6) — kolom itu tidak disalin sama sekali.
    """
    con = get_conn()
    lookup_role = settings_role or role
    row = con.execute(
        "SELECT rs.provider_id, rs.model_id, rs.temperature, rs.max_steps,"
        "       rs.context_compact_ratio,"
        "       mp.name AS provider_name, mp.base_url, mp.api_mode"
        " FROM role_settings rs JOIN model_providers mp ON mp.id = rs.provider_id"
        " WHERE rs.role = ?",
        (lookup_role,),
    ).fetchone()
    if row is None:
        return {"provider_id": None, "model_id": None, "agent_config": None}

    # N21: context window model terdeteksi (model_catalog) x rasio role =
    # batas token auto-compact untuk run ini (snapshot, agar konstan per run).
    ctx_row = con.execute(
        "SELECT context_length FROM model_catalog WHERE provider_id = ? AND model_id = ?",
        (row["provider_id"], row["model_id"])).fetchone()
    context_length = ctx_row["context_length"] if ctx_row is not None else None
    ratio = row["context_compact_ratio"] if "context_compact_ratio" in row.keys() else 0.8
    context_token_limit = (int(context_length * ratio)
                           if context_length and ratio else None)

    agent_config = {
        "provider_name": row["provider_name"],
        "base_url": row["base_url"],
        "api_mode": row["api_mode"],
        "model_id": row["model_id"],
        "temperature": row["temperature"],
        "max_steps": row["max_steps"],
        "context_compact_ratio": ratio,
        "context_length": context_length,
        "context_token_limit": context_token_limit,
        "prompt_version": DEFAULT_PROMPT_VERSION,
        "mode": ("judge" if lookup_role == "judge" else role),
    }
    return {"provider_id": row["provider_id"], "model_id": row["model_id"],
            "agent_config": agent_config}


def _assert_no_secrets(config: dict) -> None:
    """Guard: snapshot tidak boleh memuat kunci rahasia (aturan keras #6).

    Pertahanan berlapis — `load_agent_snapshot` tidak pernah memilih kolom
    rahasia, tetapi bug masa depan tidak boleh lolos ke DB. Diperiksa:
    nama kunci terlarang (rekursif) dan pola nilai yang berbentuk key.
    """
    forbidden_keys = {"api_key", "api_key_ref", "apikey", "authorization",
                      "authorization_header", "bearer", "token", "secret"}

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if str(key).lower() in forbidden_keys:
                    raise ValueError(f"snapshot agent_config memuat kunci terlarang: {key}")
                walk(value)
        elif isinstance(node, (list, tuple)):
            for item in node:
                walk(item)
        elif isinstance(node, str):
            if _SECRET_VALUE_RE.search(node):
                raise ValueError("snapshot agent_config memuat nilai berbentuk rahasia")

    walk(config)


_SECRET_VALUE_RE = re.compile(r"(?i)(bearer\s+\S|\bsk-[A-Za-z0-9]{16,})")


def build_env(target_id: str, run_id: str, role: str, prompt_path: str,
              usage_file: str | None = None) -> dict[str, str]:
    """Env CP_* untuk child (ADD 7.2).

    Rahasia **tidak** lewat env: agent membaca key dari ``api_key_ref`` (file
    0600) saat butuh, dan worker TIDAK memanggil API CP via HTTP — semua
    tulis (transkrip, tool, heartbeat) langsung ke DB (F-20). ``CP_WORKER_TOKEN``
    hanya diteruskan bila operator mengaturnya; kosong = tidak diset agar
    child tidak melihat token hampa yang terlihat sah.
    """
    env = os.environ.copy()
    env.update({
        "CP_API_URL": os.environ.get("CP_API_URL", "http://127.0.0.1:8791"),
        "CP_TARGET_ID": target_id,
        "CP_RUN_ID": run_id,
        "CP_AGENT_ID": f"{role}-{run_id}",   # identitas audit, bukan nama profil
        "CP_ROLE": role,
        "CP_PROMPT_FILE": prompt_path,
    })
    worker_token = os.environ.get("CP_WORKER_TOKEN", "")
    if worker_token:
        env["CP_WORKER_TOKEN"] = worker_token
    else:
        env.pop("CP_WORKER_TOKEN", None)
    # Toolchain deterministik (nuclei/katana/httpx/naabu/bbot) dipanggil agent
    # sebagai binary di PATH (F-18); direktori khusus diteruskan via PATH child.
    toolbin = os.environ.get("CP_TOOLBIN_DIR")
    if toolbin:
        env["PATH"] = f"{toolbin}{os.pathsep}{env.get('PATH', '')}"
    if usage_file:
        env["CP_USAGE_FILE"] = usage_file
    return env


def spawn_worker(target_id: str, role: str = "worker",
                 run_budget_s: int = 3600, extra_env: dict[str, str] | None = None,
                 prompt_path: str | None = None, usage_dir: str | None = None,
                 popen_kwargs: dict | None = None,
                 template_path: str | None = None,
                 dry_run: bool = False) -> dict:
    """Spawn satu run. Return dict {run_id, pid, pgid, proc, prompt_path, usage_file}.

    Urutan (ADD 7.1): render prompt (tolak bila placeholder tersisa) ->
    INSERT worker_runs (+ snapshot provider/model, TN0.8) ->
    Popen(start_new_session=True) -> UPDATE pid/pgid -> event task.started.
    Bila Popen gagal, row run ditutup `failed` dan pengecualian diteruskan
    (tidak ada run `running` yatim).

    Args:
        dry_run: bila True, semua langkah dijalankan KECUALI ``Popen``. Run
            dicatat `failed` dengan alasan `dry_run` dan tidak ada proses yang
            lahir. Dipakai tes dan ``tick(dry_run=True)`` supaya tes tidak
            meninggalkan proses yatim.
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
    findings = [dict(r) for r in con.execute(
        "SELECT id, title, bug_class, severity, status FROM findings"
        " WHERE target_id = ? AND status = 'draft' ORDER BY id", (target_id,))]
    rendered = render_prompt(target_row, areas, template_path,
                             role=role, findings=findings)  # guard placeholder (D-18)

    # Snapshot konfigurasi (TN0.8): dibaca sekali, dibekukan ke run ini.
    snapshot = load_agent_snapshot(role)
    if snapshot["agent_config"] is not None:
        _assert_no_secrets(snapshot["agent_config"])

    run_id = str(uuid.uuid4())
    base = usage_dir or os.environ.get("CP_USAGE_DIR", DEFAULT_USAGE_DIR)
    prompt_path = prompt_path or os.path.join(base, f"cp-prompt-{run_id}.md")
    usage_file = os.path.join(base, f"cp-usage-{run_id}.json")
    os.makedirs(base, exist_ok=True)
    with open(prompt_path, "w", encoding="utf-8") as fh:
        fh.write(rendered)

    con.execute(
        "INSERT INTO worker_runs (id, target_id, role, status, started_at,"
        " provider_id, model_id, agent_config)"
        " VALUES (?, ?, ?, 'running', ?, ?, ?, ?)",
        (run_id, target_id, role, now_utc(),
         snapshot["provider_id"], snapshot["model_id"],
         json.dumps(snapshot["agent_config"], ensure_ascii=False)
         if snapshot["agent_config"] is not None else None),
    )
    con.commit()

    env = build_env(target_id, run_id, role, prompt_path, usage_file)
    if extra_env:
        env.update(extra_env)

    if dry_run:
        # Tidak ada Popen: run ditutup seketika, tidak ada proses yatim.
        con.execute(
            "UPDATE worker_runs SET status='failed', ended_at=?, end_reason='dry_run' WHERE id=?",
            (now_utc(), run_id))
        insert_event(con, agent_id=env["CP_AGENT_ID"], event_type="task.started", severity="info",
                     payload={"target_id": target_id, "run_id": run_id, "role": role,
                              "dry_run": True},
                     target_id=target_id, run_id=run_id)
        con.commit()
        return {"run_id": run_id, "pid": None, "pgid": None, "proc": None,
                "prompt_path": prompt_path, "usage_file": usage_file,
                "agent_id": env["CP_AGENT_ID"], "cmd": agent_command(run_id),
                "dry_run": True}

    cmd = agent_command(run_id)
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
            "cmd": cmd}
