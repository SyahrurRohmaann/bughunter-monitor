# Task: M5 verifier (replay deterministik, gate deterministic, hakim independen)

Repo: D:\Project Web\bughunter-monitor (Python 3.12, FastAPI, SQLite WAL). Read AGENTS.md, docs/02-technical-design.md §4.3, docs/00-decision-log.md (D-17, D-19, F-15). Respond in Indonesian.

## Scope you own
- controlplane/verifier/__init__.py (new)
- controlplane/verifier/replay.py (new)
- controlplane/verifier/gates.py (new)
- controlplane/verifier/judge.py (new)
- tests/test_m5_verifier.py (new)
API layer already exists and is tested: controlplane/api/routers/findings.py (ingest/draft/status) and controlplane/api/redact.py. Do NOT edit them. Do NOT edit controlplane/orchestrator/*, controlplane/db/*, controlplane/api/*, controlplane/web/*.

## Contracts
- T5.3 replay: take a finding's `raw_request_response`, replay it against a host that MUST be inside the target's `in_scope_hosts` (JSON array in targets table). Out-of-scope host = refuse + raise/write `scope.violation` event, never send the request. On success fill `verification_proof`, run with role=verifier (worker_runs.role='verifier'), event types from registry only.
- T5.4 gates: deterministic checks that run without marker files (D-17): quarantine, novelty, ledger, credential, template, evidence-locus. Each returns a verdict object with a stable, documented shape; no LLM involved here.
- T5.5 judge: independent judge using a DIFFERENT model/profile from the worker (D-19). Never use an uncensored model. The judge must be injectable (a callable/model id passed in) so tests never hit a network.

## Hard rules
1. No flat-file state. 3. Status changes only via controlplane/db/transitions.py. 4. Nothing may mark a finding `valid` without verification_proof + raw_request_response (DB CHECK enforces it too). 5. Never run a tool/request against a host outside in_scope_hosts (hard rule #5): validate the host with a glob matcher before any network call. 6. Never log secrets; reuse controlplane/api/redact.py.
8. event_type must already exist in controlplane/db/registry.py (scope.violation, finding.status_changed, tool.call are there). Do not invent new event types without adding one line to registry.py and saying so.

## Evidence required in your final report
- `python -m pytest tests/test_m5_verifier.py tests/ -q` all pass.
- Proof that out-of-scope replay is REFUSED (a test that asserts no request was made - monkeypatch the transport and assert zero calls).
- Proof that `valid` cannot be reached without proof+raw_rr (409 path).
- Proof the judge uses a different model/profile from the worker, and that tests inject a fake judge (no network).
- Non-zero pytest exit = Task failed.

## Definition of done
Tests pass; no network in tests; scope guard proven; log deviations in docs/00-decision-log.md section F (F-16+). Commit per task ID `<task-id>: <ringkasan verba>` ending with `Co-Authored-By: Claude Code <noreply@anthropic.com>`.
