# Task: finish M4 orchestrator (spawn, kill, recovery, usage)

Repo: D:\Project Web\bughunter-monitor (Python 3.12, FastAPI, SQLite WAL). Read AGENTS.md and docs/00-decision-log.md (F-12..F-15) first. Respond in Indonesian.

## Scope you own
- controlplane/orchestrator/spawn.py (new)
- controlplane/orchestrator/kill.py (new)
- controlplane/orchestrator/recovery.py (new)
- controlplane/orchestrator/usage.py (new)
- controlplane/orchestrator/worker_prompt.md (new template, OQ-1 placeholders {target} {scope} {areas})
- tests/test_m4_process.py (new)
Do NOT edit breaker.py, claim.py, loop.py, liveness.py, gate_timeout.py (already done and tested), nor any file under controlplane/api, controlplane/db, controlplane/web.

## Contracts (from docs/02-technical-design.md §3.1-3.5, 06-implementation-plan.md T4.3/T4.5/T4.7/T4.8)
- T4.3 spawn: `Popen(..., start_new_session=True)` (hard rule #2, D-01). Persist pid AND pgid into worker_runs (INSERT worker_runs before spawn or immediately after, status='running'). Pass env CP_* prefix vars. Render worker_prompt.md from DB data (D-18) with placeholders; refuse to run if any placeholder remains (mirror "ERROR: placeholder left unsubstituted" behaviour). Profile per role: worker -> env CP_WORKER_PROFILE default "worker1"; verifier -> CP_VERIFIER_PROFILE default "ahmed" (decision F-15). Profile name goes to the Hermes command only, NEVER into worker_runs or agent_id; audit identity is env CP_AGENT_ID.
- T4.5 kill: kill_process_group(pgid) does os.killpg(pgid, SIGTERM), grace 5s, then SIGKILL, then reap. On non-POSIX (Windows dev) degrade safely without crashing (no os.killpg attribute) and say so in the return value.
- T4.7 recovery: on startup, SELECT worker_runs WHERE status='running'; if pgid alive -> killpg + status='orphaned'; targets left active without a live run -> count as failed cycle; insert exactly one event `orchestrator.recovered` with the recovered count.
- T4.8 usage: read a `--usage-file` (JSON or JSONL) ONCE per cycle, write rows to usage_counters (window_start, provider, tokens_in, tokens_out, requests), insert one `usage.reported` event. Never re-read the same file twice in a cycle.

## Hard rules that your code must respect
1. No flat-file status (no targets.json, state.json, marker files). Everything through SQLite.
2. Every process spawn uses start_new_session=True; every kill uses os.killpg(pgid, ...). Forbidden: pkill -f, killall, killing by process name.
3. State changes only via controlplane/db/transitions.py. Never `UPDATE targets SET status` directly.
6. Never log or store secrets. Redact via controlplane/api/redact.py when writing payloads that may contain credentials.
8. event_type must be registered in controlplane/db/registry.py; the registry already has task.started, worker.killed, worker.timeout, orchestrator.recovered, usage.reported - use those names exactly. If you truly need a new type, add it to registry.py ONLY and note it in your report (that file is shared, so keep the diff to one line).

## Evidence required in your final report
- `python -m pytest tests/test_m4_orchestrator.py tests/test_m4_process.py -q` output: all pass, plus the full-suite `python -m pytest tests/ -q`.
- `python -m py_compile` on each new file.
- For spawn: prove start_new_session=True is actually passed (assert on the Popen kwargs, or a monkeypatched subprocess probe) and that pgid is persisted - do not claim it, show the assertion.
- For kill: a real child+grandchild process tree (python -c subprocess) killed on POSIX; on Windows show the graceful degradation path is exercised and returns cleanly.
- For recovery: a seeded running run gets orphaned and exactly one orchestrator.recovered event exists.
- For usage: same file read twice in one cycle inserts only one batch.
- Note explicitly which tests are Windows-skipped and why. Non-zero pytest exit = Task failed.

## Definition of done
Tests pass, no direct status UPDATE, no flat files, no secrets in logs/payloads, and a short entry appended to docs/00-decision-log.md under section F (rows F-16+) for any deviation you had to take. Commit per task ID with message format `<task-id>: <ringkasan verba>` and end the commit message with the line `Co-Authored-By: Claude Code <noreply@anthropic.com>`.
