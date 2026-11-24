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
import sys

from controlplane.agent import prompt as prompt_mod
from controlplane.agent.client import AgentClient, ProviderError, ProviderHTTPError, ProviderTimeout
from controlplane.agent.tools import (
    SCOPE_VIOLATION_EXIT,
    ToolExecContext,
    ToolOutcome,
    execute_tool,
    http_request,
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

DEFAULT_MAX_STEPS = int(os.environ.get("CP_AGENT_MAX_STEPS", "60"))


class AgentLoop:
    """Satu run agent. Instance dibuat per ``worker_runs.id``."""

    def __init__(self, *, run_id: str, target_id: str, client: AgentClient,
                 con=None, in_scope_hosts: list[str] | None = None,
                 areas: list[dict] | None = None, max_steps: int | None = None,
                 agent_id: str = "", executors: dict | None = None,
                 transport=None, temperature: float | None = None):
        self.run_id = run_id
        self.target_id = target_id
        self.client = client
        self.con = con if con is not None else get_conn()
        self.in_scope_hosts = in_scope_hosts or []
        self.areas = areas or []
        self.max_steps = max_steps if max_steps is not None else DEFAULT_MAX_STEPS
        self.agent_id = agent_id or f"worker-{run_id}"
        self.temperature = temperature
        self._seq = 0
        self._tool_seq = 0

        base = {"run_tool": run_binary, "http_request": http_request}
        if executors:
            base.update(executors)
        self.ctx = ToolExecContext(
            in_scope_hosts=self.in_scope_hosts,
            executors=base,
            db=self.con,
            run_id=self.run_id,
            target_id=self.target_id,
            agent_id=self.agent_id,
        )
        # Seam transport untuk http_request di tes.
        self.ctx.transport = transport  # type: ignore[attr-defined]

    # --- persistensi ---------------------------------------------------------

    def _persist_message(self, role: str, content: str | None = None,
                         tool_calls: list | None = None, tool_call_id: str | None = None) -> int:
        """Tulis satu baris transkrip. ``seq`` unik dan berurutan per run."""
        payload = json.dumps(tool_calls, ensure_ascii=False) if tool_calls is not None else None
        cur = self.con.execute(
            "INSERT INTO agent_messages (run_id, seq, role, content, tool_calls, tool_call_id)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (self.run_id, self._seq, role, content, payload, tool_call_id),
        )
        self._seq += 1
        return int(cur.lastrowid)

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
        insert_event(self.con, agent_id=self.agent_id, event_type=event_type,
                     severity=severity, payload=payload,
                     target_id=self.target_id or None, run_id=self.run_id)

    def heartbeat(self) -> None:
        self.con.execute(
            "UPDATE worker_runs SET last_heartbeat_at = ? WHERE id = ?",
            (now_utc(), self.run_id),
        )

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

    # --- loop ----------------------------------------------------------------

    def run(self) -> int:
        """Jalankan loop. Return exit code (0/10/20/30)."""
        try:
            system = prompt_mod.render_system_prompt()
            task = prompt_mod.render_task_prompt(
                {"id": self.target_id, "in_scope_hosts": json.dumps(self.in_scope_hosts)},
                self.areas,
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
        tools = tool_specs()

        for step in range(self.max_steps):
            if self._kill_switch_active():
                self._event("agent.step", {"step": step, "stopped": "kill_switch"})
                self._commit()
                return EXIT_STEPS

            self._event("model.request", {"step": step, "model": self.client.model_id})
            self._commit()
            try:
                result = self.client.chat(messages, tools, temperature=self.temperature)
            except ProviderTimeout as exc:
                self._event("model.response", {"step": step, "error": "timeout",
                                               "detail": str(exc)}, severity="error")
                self._commit()
                return EXIT_STEPS
            except ProviderHTTPError as exc:
                self._event("model.response", {"step": step, "error": "http",
                                               "status": exc.status}, severity="error")
                self._commit()
                return EXIT_STEPS
            except ProviderError as exc:
                self._event("model.response", {"step": step, "error": "provider",
                                               "detail": str(exc)}, severity="error")
                self._commit()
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

            self._commit()

        self._event("agent.step", {"stopped": "max_steps", "max_steps": self.max_steps},
                    severity="warn")
        self._commit()
        return EXIT_STEPS


def run_agent(*, run_id: str, target_id: str, client: AgentClient,
              con=None, in_scope_hosts=None, areas=None, max_steps=None,
              agent_id: str = "", executors=None, transport=None,
              temperature=None) -> int:
    """Fasad untuk tes dan ``__main__``."""
    loop = AgentLoop(
        run_id=run_id, target_id=target_id, client=client, con=con,
        in_scope_hosts=in_scope_hosts, areas=areas, max_steps=max_steps,
        agent_id=agent_id, executors=executors, transport=transport,
        temperature=temperature,
    )
    return loop.run()


def main(argv: list[str] | None = None) -> int:
    """Titik masuk proses: ``python -m controlplane.agent.loop --run-id <id>``."""
    parser = argparse.ArgumentParser(prog="controlplane.agent.loop")
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args(argv)

    sys.stderr.write(f"[agent] run {args.run_id}: entry point runtime belum dirakit di N1\n")
    return EXIT_STEPS


if __name__ == "__main__":  # pragma: no cover - dipanggil sebagai proses
    raise SystemExit(main())
