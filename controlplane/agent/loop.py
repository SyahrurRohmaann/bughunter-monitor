"""Loop agent runtime (TN1.4, TN1.6).

Urutan per langkah:

1. bangun transkrip dari DB + prompt sistem;
2. ``client.chat`` (event ``model.request`` / ``model.response``);
3. untuk tiap ``tool_call``: validasi → **scope check** → eksekusi → simpan hasil;
4. ulangi sampai ``finish``, ``max_steps`` habis, atau pelanggaran scope.

Kontrak exit (dipakai ``breaker.py``):

======  ===========================================================
0       selesai normal (``finish`` dipanggil)
10      gate diminta (``request_gate``) — tanpa penalti attempt
20      pelanggaran scope (hard rule #5)
30      ``max_steps`` habis / kegagalan provider
======  ===========================================================

Transkrip (``agent_messages``) dan riwayat tool (``tool_invocations``) ditulis
ke SQLite, **bukan** file flat (aturan keras #1).
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

from controlplane.agent import prompt as prompt_mod
from controlplane.agent.client import AgentClient, ProviderError, ProviderHTTPError, ProviderTimeout
from controlplane.agent.tools import (
    SCOPE_VIOLATION_EXIT,
    HostRateLimiter,
    ToolExecContext,
    ToolOutcome,
    email_alias_create,
    email_alias_delete,
    email_inbox,
    execute_tool,
    finish,
    heartbeat,
    http_request,
    list_areas,
    read_secret_ref,
    report_area,
    report_finding,
    request_gate,
    run_binary,
    tool_specs,
)
from controlplane.api.redact import redact_text
from controlplane.db.conn import get_conn, now_utc
from controlplane.db.queries import insert_event
from controlplane.db.seed import get_switches

__all__ = [
    "EXIT_OK", "EXIT_GATE", "EXIT_SCOPE", "EXIT_STEPS",
    "AgentLoop", "run_agent",
]

EXIT_OK = 0
EXIT_GATE = 10
EXIT_SCOPE = 20
EXIT_STEPS = 30

DEFAULT_MAX_STEPS = int(os.environ.get("CP_AGENT_MAX_STEPS", "180"))

# Retry per langkah model untuk error transien provider (503/429/timeout).
MODEL_CALL_ATTEMPTS = max(1, int(os.environ.get("CP_MODEL_CALL_ATTEMPTS", "3")))

# Auto-compact (N19): batas estimasi token transkrip sebelum dipangkas.
# 0/nonaktif = tanpa kompak. Estimasi kasar ~4 char/token (gerbang, bukan
# tokenizer presisi). System + task + pesan terakhir selalu dipertahankan.
CONTEXT_TOKEN_LIMIT = int(os.environ.get("CP_CONTEXT_TOKEN_LIMIT", "100000"))
CONTEXT_KEEP_TAIL = max(2, int(os.environ.get("CP_CONTEXT_KEEP_TAIL", "6")))
COMPACT_SUMMARY_MAX_LINES = 80


class AgentLoop:
    """Satu run agent. Instance dibuat per ``worker_runs.id``."""

    def __init__(self, *, run_id: str, target_id: str, client: AgentClient,
                 con=None, in_scope_hosts: list[str] | None = None,
                 areas: list[dict] | None = None, max_steps: int | None = None,
                 agent_id: str = "", executors: dict | None = None,
                 transport=None, temperature: float | None = None,
                 role: str = "worker", judge_fn=None, findings: list[dict] | None = None,
                 context_token_limit: int | None = None):
        self.run_id = run_id
        self.target_id = target_id
        self.client = client
        self.con = con if con is not None else get_conn()
        self.in_scope_hosts = in_scope_hosts or []
        self.areas = areas or []
        self.findings = findings or []
        self.max_steps = max_steps if max_steps is not None else DEFAULT_MAX_STEPS
        self.agent_id = agent_id or f"worker-{run_id}"
        self.temperature = temperature
        self.role = role
        # N21: batas token auto-compact snapshot run (dari model_catalog.context_length
        # x context_compact_ratio). None -> pakai default env CONTEXT_TOKEN_LIMIT.
        self.context_token_limit = context_token_limit
        # Resume aman: run yang di-spawn ulang (retry/breaker re-queue) memakai
        # run_id yang sama. Mulai dari MAX(seq)+1 supaya UNIQUE(run_id, seq) tidak
        # dilanggar dan transkrip lama tidak tertimpa.
        self._seq = self._next_seq("agent_messages")
        self._tool_seq = self._next_seq("tool_invocations")

        base = {"run_tool": run_binary, "http_request": http_request,
                "list_areas": list_areas, "report_area": report_area,
                "report_finding": report_finding, "request_gate": request_gate,
                "heartbeat": heartbeat, "finish": finish,
                "read_secret_ref": read_secret_ref, "email_inbox": email_inbox,
                "email_alias_create": email_alias_create,
                "email_alias_delete": email_alias_delete}
        if executors:
            base.update(executors)
        secrets_dir = os.environ.get("CP_SECRETS_DIR")
        if not secrets_dir:
            secrets_dir = str(Path(os.environ.get("CP_USAGE_DIR", ".")) / "secrets")
        self.ctx = ToolExecContext(
            in_scope_hosts=self.in_scope_hosts,
            executors=base,
            db=self.con,
            run_id=self.run_id,
            target_id=self.target_id,
            agent_id=self.agent_id,
            role=role,
            judge_fn=judge_fn,
            rate_limiter=HostRateLimiter(),
            secrets_dir=secrets_dir,
        )
        # Seam transport untuk http_request di tes.
        self.ctx.transport = transport  # type: ignore[attr-defined]

    # --- persistensi ---------------------------------------------------------

    def _next_seq(self, table: str) -> int:
        """Seq pertama yang bebas untuk run ini (tabel transkrip/tool)."""
        try:
            row = self.con.execute(
                f"SELECT COALESCE(MAX(seq), -1) + 1 FROM {table} WHERE run_id = ?",
                (self.run_id,)).fetchone()
            return int(row[0]) if row and row[0] is not None else 0
        except Exception:  # noqa: BLE001 - tabel belum ada -> mulai dari 0
            return 0


    def _persist_message(self, role: str, content: str | None = None,
                         tool_calls: list | None = None, tool_call_id: str | None = None) -> int:
        """Tulis satu baris transkrip. ``seq`` unik dan berurutan per run."""
        payload = json.dumps(tool_calls, ensure_ascii=False) if tool_calls is not None else None
        cur = self._write_retry(
            "INSERT INTO agent_messages (run_id, seq, role, content, tool_calls, tool_call_id)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (self.run_id, self._seq, role, content, payload, tool_call_id),
        )
        self._seq += 1
        return int(cur.lastrowid) if cur is not None else 0

    def _persist_tool(self, name: str, args: dict, outcome: ToolOutcome) -> None:
        in_scope = None
        if outcome.in_scope is not None:
            in_scope = 1 if outcome.in_scope else 0
        # Pelanggaran scope: tool TIDAK PERNAH dijalankan, jadi tidak ada exit
        # code tool. 20 adalah exit code PROSES, bukan hasil tool. DB CHECK
        # `in_scope=0 -> exit_code IS NULL` menegakkan bukti struktural ini
        # (aturan keras #5); menulis 20 di sini ditolak DB dan itu benar.
        tool_exit = None if in_scope == 0 else outcome.exit_code
        self.con.execute(
            "INSERT INTO tool_invocations"
            " (run_id, seq, tool_name, args, target_host, in_scope, exit_code,"
            "  output_excerpt, duration_ms)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (self.run_id, self._tool_seq, name, json.dumps(args, ensure_ascii=False),
             outcome.target_host, in_scope, tool_exit,
             (outcome.content or "")[:8192], outcome.duration_ms),
        )
        self._tool_seq += 1

    def _event(self, event_type: str, payload: dict, severity: str = "info") -> None:
        """Tulis event; lock SQLite sesaat di-retry, bukan mematikan run.

        Beberapa proses menulis DB yang sama (API, orchestrator, worker,
        verifier). `busy_timeout` 5 dtk bisa terlampaui; sebelumnya exception
        di sini lolos ke atas dan mematikan proses (exit 1) sehingga run
        tertinggal `running` sebagai zombie. Kegagalan event tidak boleh
        menghentikan audit — cukup dicatat ke stderr.
        """
        for attempt in range(4):
            try:
                insert_event(self.con, agent_id=self.agent_id, event_type=event_type,
                             severity=severity, payload=payload,
                             target_id=self.target_id or None, run_id=self.run_id)
                return
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() or attempt == 3:
                    sys.stderr.write(f"[agent] event {event_type} gagal: {exc}\n")
                    return
                time.sleep(0.2 * (2 ** attempt))
                try:
                    self.con.rollback()
                except sqlite3.Error:
                    pass

    def _write_retry(self, sql: str, params: tuple):
        """Jalankan satu statement; retry singkat bila DB terkunci. None bila gagal."""
        for attempt in range(4):
            try:
                return self.con.execute(sql, params)
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() or attempt == 3:
                    sys.stderr.write(f"[agent] write gagal: {exc}\n")
                    return None
                try:
                    self.con.rollback()
                except sqlite3.Error:
                    pass
                time.sleep(0.2 * (2 ** attempt))
        return None

    def heartbeat(self) -> None:
        self._write_retry(
            "UPDATE worker_runs SET last_heartbeat_at = ? WHERE id = ?",
            (now_utc(), self.run_id),
        )
        self._commit()

    def _kill_switch_active(self) -> bool:
        try:
            return get_switches().get("kill_switch_active") == "1"
        except Exception:  # noqa: BLE001 - switch tidak tersedia bukan alasan crash
            return False

    def _commit(self) -> None:
        try:
            self.con.commit()
        except Exception:  # noqa: BLE001
            pass

    # --- auto-compact konteks (N19) -------------------------------------------

    def _estimate_tokens(self, messages: list[dict]) -> int:
        """Estimasi token transkrip (~4 karakter per token, cukup untuk gerbang).

        Bukan tokenizer presisi; fungsinya memicu kompak sebelum provider
        menolak permintaan karena context overflow.
        """
        chars = sum(len(str(m.get("content") or ""))
                    + len(json.dumps(m.get("tool_calls") or [], ensure_ascii=False))
                    for m in messages)
        return chars // 4

    def _maybe_compact(self, messages: list[dict], step: int) -> list[dict]:
        """Pangkas transkrip bila mendekati batas konteks (auto-compact, N19).

        Sistem + user (task) TERAKHIR selalu utuh — kemampuan agent tidak
        berkurang, hanya riwayat tengah yang diringkas. Pasangan
        assistant+tool ditukar satu pesan user berisi ringkasan (tool result
        dipotong per pesan). Fallback chain P4.2 tidak tersentuh.
        """
        limit = self.context_token_limit if self.context_token_limit else CONTEXT_TOKEN_LIMIT
        if limit <= 0 or self._estimate_tokens(messages) < limit:
            return messages
        if len(messages) <= CONTEXT_KEEP_TAIL + 2:
            return messages
        head = messages[:2]
        middle = messages[2:-CONTEXT_KEEP_TAIL]
        tail = messages[-CONTEXT_KEEP_TAIL:]
        summary_lines = []
        for m in middle:
            role = m.get("role")
            if role == "assistant":
                content = (m.get("content") or "").strip()
                if content:
                    summary_lines.append(f"assistant: {content[:200]}")
                for tc in (m.get("tool_calls") or []):
                    fn = (tc.get("function") or {})
                    summary_lines.append(
                        f"assistant memanggil {fn.get('name', '?')}({fn.get('arguments', '')[:120]})")
            elif role == "tool":
                summary_lines.append(
                    f"hasil tool: {(m.get('content') or '')[:300]}")
        compact_note = (
            "[KONTEKS DIPANGKAS OTOMATIS — ringkasan langkah sebelumnya]\n"
            + "\n".join(summary_lines[-COMPACT_SUMMARY_MAX_LINES:])
        ) if summary_lines else "[KONTEKS DIPANGKAS OTOMATIS]"
        compacted = head + [{"role": "user", "content": compact_note}] + tail
        self._event("agent.step", {
            "step": step, "compacted": True,
            "limit": limit,
            "before_tokens": self._estimate_tokens(messages),
            "after_tokens": self._estimate_tokens(compacted),
            "middle_messages": len(middle),
        })
        self._commit()
        return compacted

    # --- loop ----------------------------------------------------------------

    def _call_model(self, messages: list[dict], tools: list[dict], step: int):
        """Satu panggilan model dengan retry untuk error transien (429/5xx/timeout).

        Provider gateway kadang membalas 503 sesaat (model upstream sedang
        di-route ulang). Tanpa retry di sini, satu 503 mengakhiri seluruh run
        (exit 30) dan—karena dihitung attempt—target berisiko ter-quarantine.
        Error non-transien (4xx selain 429, protokol rusak) langsung menyerah.
        Return ChatResult, atau None bila run harus berhenti (exit 30).
        """
        attempts = MODEL_CALL_ATTEMPTS if MODEL_CALL_ATTEMPTS > 0 else 1
        for attempt in range(attempts):
            try:
                return self.client.chat(messages, tools, temperature=self.temperature)
            except ProviderTimeout as exc:
                if self._retry_or_stop(step, "timeout", str(exc), attempt, attempts):
                    continue
                return None
            except ProviderHTTPError as exc:
                transient = exc.status == 429 or exc.status >= 500
                if self._retry_or_stop(step, "http", f"status={exc.status}",
                                       attempt, attempts, transient):
                    continue
                return None
            except ProviderError as exc:
                if self._retry_or_stop(step, "provider", str(exc), attempt, attempts,
                                       transient=False):
                    continue
                return None

    def _retry_or_stop(self, step: int, error: str, detail: str, attempt: int,
                       attempts: int, transient: bool = True) -> bool:
        """Catat error; True = coba lagi, False = hentikan run (exit 30)."""
        last = attempt + 1 >= attempts
        if transient and not last:
            wait = min(2 ** attempt, 8)
            self._event("model.response", {"step": step, "error": error,
                                           "detail": detail, "retry_in_s": wait},
                        severity="warn")
            self._commit()
            time.sleep(wait)
            return True
        self._event("model.response", {"step": step, "error": error,
                                       "detail": detail, "attempts": attempt + 1},
                    severity="error")
        self._commit()
        return False

    def run(self) -> int:
        """Jalankan loop. Return exit code (0/10/20/30)."""
        try:
            system = prompt_mod.render_system_prompt(role=self.role)
            task = prompt_mod.render_task_prompt(
                {"id": self.target_id, "in_scope_hosts": json.dumps(self.in_scope_hosts)},
                self.areas,
                role=self.role,
                findings=self.findings,
            )
        except ValueError as exc:
            self._event("agent.step", {"error": "prompt_invalid", "detail": str(exc)}, severity="error")
            self._commit()
            return EXIT_STEPS

        self._persist_message("system", system)
        self._persist_message("user", task)
        self.heartbeat()
        self._commit()

        messages = [{"role": "system", "content": system},
                    {"role": "user", "content": task}]
        tools = tool_specs(role=self.role)

        for step in range(self.max_steps):
            if self._kill_switch_active():
                self._event("agent.step", {"step": step, "stopped": "kill_switch"})
                self._commit()
                return EXIT_STEPS

            self._event("model.request", {"step": step, "model": self.client.model_id})
            self._commit()
            messages = self._maybe_compact(messages, step)
            result = self._call_model(messages, tools, step)
            if result is None:
                return EXIT_STEPS

            self._event("model.response", {
                "step": step, "finish_reason": result.finish_reason,
                "tool_calls": len(result.tool_calls),
                "usage": result.usage,
            })
            self.heartbeat()

            assistant_tool_calls = [
                {"id": c.id, "type": "function",
                 "function": {"name": c.name, "arguments": c.raw_arguments or "{}"}}
                for c in result.tool_calls
            ] or None
            self._persist_message("assistant", result.content, assistant_tool_calls)
            messages.append({
                "role": "assistant",
                "content": result.content,
                **({"tool_calls": assistant_tool_calls} if assistant_tool_calls else {}),
            })

            if not result.tool_calls:
                # Model berhenti tanpa memanggil finish: tutup sebagai selesai.
                self._event("agent.step", {"step": step, "stopped": "no_tool_calls"})
                self._commit()
                return EXIT_OK

            for call in result.tool_calls:
                outcome = execute_tool(call.name, call.arguments, self.ctx)
                self._persist_tool(call.name, call.arguments, outcome)
                self._persist_message("tool", outcome.content, tool_call_id=call.id)
                messages.append({"role": "tool", "tool_call_id": call.id,
                                 "content": outcome.content})

                if outcome.scope_violation:
                    self._event("scope.violation", {
                        "tool": call.name, "target_host": outcome.target_host,
                        "reason": "out_of_scope",
                    }, severity="error")
                    self._commit()
                    return SCOPE_VIOLATION_EXIT

                self._event("tool.result", {
                    "tool": call.name,
                    "exit_code": outcome.exit_code,
                    "in_scope": outcome.in_scope,
                    "duration_ms": outcome.duration_ms,
                }, severity="error" if outcome.is_error else "info")

                if call.name == "finish":
                    summary = str(call.arguments.get("summary", ""))
                    self._event("task.completed", {"summary": redact_text(summary)[:2000]})
                    self._commit()
                    return EXIT_OK

                if call.name == "request_gate":
                    self._commit()
                    return EXIT_GATE

                # Executor bisa menandai `terminal` sendiri (mis. gate). Hormati
                # exit code-nya tanpa menulis event tambahan.
                if outcome.terminal:
                    self._commit()
                    return outcome.exit_code if outcome.exit_code is not None else EXIT_OK

            self._commit()

        pending = [
            {"id": r["id"], "scope": r["scope"], "status": r["status"]}
            for r in self.con.execute(
                "SELECT id, scope, status FROM target_areas"
                " WHERE target_id = ? AND status <> 'closed' ORDER BY id",
                (self.target_id,)).fetchall()
        ]
        self._event("agent.step", {
            "stopped": "max_steps", "max_steps": self.max_steps,
            "areas_pending": pending,
        }, severity="warn")
        self._commit()
        return EXIT_STEPS


def run_agent(*, run_id: str, target_id: str, client: AgentClient,
              con=None, in_scope_hosts=None, areas=None, max_steps=None,
              agent_id: str = "", executors=None, transport=None,
              temperature=None, role: str = "worker", judge_fn=None,
              findings: list[dict] | None = None,
              context_token_limit: int | None = None) -> int:
    """Fasad untuk tes dan ``__main__``."""
    loop = AgentLoop(
        run_id=run_id, target_id=target_id, client=client, con=con,
        in_scope_hosts=in_scope_hosts, areas=areas, max_steps=max_steps,
        agent_id=agent_id, executors=executors, transport=transport,
        temperature=temperature, role=role, judge_fn=judge_fn, findings=findings,
        context_token_limit=context_token_limit,
    )
    return loop.run()


def _load_run_context(con, run_id: str) -> dict:
    """Muat semua yang dibutuhkan satu run dari DB (bukan dari file flat).

    Raises:
        LookupError: run/target/provider tidak ada, atau snapshot tidak lengkap.
    """
    run = con.execute(
        "SELECT id, target_id, role, provider_id, model_id, agent_config"
        " FROM worker_runs WHERE id = ?", (run_id,)
    ).fetchone()
    if run is None:
        raise LookupError(f"run tidak ada: {run_id}")

    target = con.execute(
        "SELECT id, in_scope_hosts FROM targets WHERE id = ?", (run["target_id"],)
    ).fetchone()
    if target is None:
        raise LookupError(f"target tidak ada untuk run {run_id}")

    hosts = target["in_scope_hosts"]
    try:
        hosts = json.loads(hosts)
    except (ValueError, TypeError):
        hosts = [hosts] if hosts else []
    if not isinstance(hosts, list):
        hosts = []

    areas = [dict(r) for r in con.execute(
        "SELECT scope, bug_classes FROM target_areas WHERE target_id = ? ORDER BY id",
        (target["id"],))]

    config = {}
    if run["agent_config"]:
        try:
            config = json.loads(run["agent_config"])
        except (ValueError, TypeError):
            config = {}

    provider = None
    if run["provider_id"]:
        provider = con.execute(
            "SELECT base_url, api_key_ref, api_mode FROM model_providers WHERE id = ?",
            (run["provider_id"],)
        ).fetchone()

    findings = [dict(r) for r in con.execute(
        "SELECT id, title, bug_class, severity, status FROM findings"
        " WHERE target_id = ? AND status = 'draft' ORDER BY id", (target["id"],))]

    return {
        "run_id": run_id,
        "target_id": run["target_id"],
        "role": run["role"],
        "in_scope_hosts": [str(h) for h in hosts],
        "areas": areas,
        "findings": findings,
        "agent_config": config,
        "provider": dict(provider) if provider else None,
        "model_id": run["model_id"] or config.get("model_id"),
        "max_steps": config.get("max_steps"),
        "temperature": config.get("temperature"),
        "context_token_limit": config.get("context_token_limit"),
        "api_mode": (config.get("api_mode")
                     or (provider["api_mode"] if provider else "chat_completions")),
    }


def _build_client(ctx: dict) -> AgentClient:
    """Bangun klien dari snapshot run. Key dibaca dari file, tidak lewat env."""
    provider = ctx["provider"]
    if provider is None:
        raise LookupError("run tidak punya provider (role_settings belum diset)")
    if not ctx["model_id"]:
        raise LookupError("run tidak punya model_id")
    return AgentClient(
        base_url=provider["base_url"],
        model_id=ctx["model_id"],
        api_key_ref=provider["api_key_ref"],
        api_mode=ctx["api_mode"] or "chat_completions",
    )


def _judge_fn_for(ctx: dict, client: AgentClient):
    """Bangun callable hakim untuk ``judge_finding`` bila run ini bermode hakim.

    ``worker_runs.role`` hanya punya worker|verifier; mode hakim tercatat di
    ``agent_config.mode`` (F-21). Worker/verifier biasa tidak pernah menjalankan
    tool ini, jadi None aman.
    """
    config = ctx.get("agent_config") or {}
    if config.get("mode") != "judge":
        return None

    def _judge(prompt: str) -> str:
        result = client.chat([{"role": "user", "content": prompt}], tools=None)
        return result.content or ""

    return _judge


def _close_run(con, run_id: str, exit_code: int) -> None:
    """Tutup worker_runs sesuai exit code (mirroring breaker.apply_exit)."""
    status = "succeeded" if exit_code == EXIT_OK else "failed"
    con.execute(
        "UPDATE worker_runs SET status=?, exit_code=?, ended_at=?, end_reason=? WHERE id=?",
        (status, exit_code, now_utc(), f"agent_exit_{exit_code}", run_id),
    )


def main(argv: list[str] | None = None) -> int:
    """Titik masuk proses: ``python -m controlplane.agent.loop --run-id <id>``.

    Semua konteks (target, scope, area, provider, model) dibaca dari DB. API key
    dibaca dari file ``api_key_ref`` di dalam klien — **tidak** lewat env.

    Return exit code proses (0/10/20/30). Kegagalan konfigurasi juga 30, karena
    itu jalur "gagal sementara" yang sudah dipahami breaker.
    """
    parser = argparse.ArgumentParser(prog="controlplane.agent.loop")
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args(argv)

    con = get_conn()
    try:
        ctx = _load_run_context(con, args.run_id)
    except LookupError as exc:
        sys.stderr.write(f"[agent] {args.run_id}: {exc}\n")
        _close_run(con, args.run_id, EXIT_STEPS)
        try:
            con.commit()
        except Exception:  # noqa: BLE001
            pass
        return EXIT_STEPS

    try:
        client = _build_client(ctx)
    except (LookupError, ValueError) as exc:
        sys.stderr.write(f"[agent] {args.run_id}: {exc}\n")
        _close_run(con, args.run_id, EXIT_STEPS)
        try:
            con.commit()
        except Exception:  # noqa: BLE001
            pass
        return EXIT_STEPS

    try:
        exit_code = run_agent(
            run_id=ctx["run_id"],
            target_id=ctx["target_id"],
            client=client,
            con=con,
            in_scope_hosts=ctx["in_scope_hosts"],
            areas=ctx["areas"],
            max_steps=ctx["max_steps"],
            agent_id=f"{ctx['role']}-{ctx['run_id']}",
            temperature=ctx["temperature"],
            context_token_limit=ctx.get("context_token_limit"),
            role=ctx["role"],
            judge_fn=_judge_fn_for(ctx, client),
            findings=ctx["findings"],
        )
    except Exception as exc:  # noqa: BLE001 - crash tetap ditutup, jangan zombie
        # Exception tak tertangkap di loop (parse/tool/SQLite non-lock) dulu
        # lolos ke interpreter: exit 1 dan _close_run terlewat. Row tetap
        # 'running', dan breaker.sweep_exits hanya memeriksa 'failed' -> slot
        # MAX_WORKERS tersandung sampai heartbeat timeout (15 mnt).
        sys.stderr.write(f"[agent] {ctx['run_id']}: run crash: {exc!r}\n")
        exit_code = EXIT_STEPS
    _close_run(con, ctx["run_id"], exit_code)
    try:
        con.commit()
    except Exception:  # noqa: BLE001
        pass
    return exit_code


if __name__ == "__main__":  # pragma: no cover - dipanggil sebagai proses
    raise SystemExit(main())
