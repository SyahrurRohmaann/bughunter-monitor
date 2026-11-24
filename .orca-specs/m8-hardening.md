# Task: M8 hardening (scope wrapper, backup/prune, systemd, security audit, runbook)

Repo: D:\Project Web\bughunter-monitor (Python 3.12, FastAPI, SQLite WAL). Read AGENTS.md §4, docs/02-technical-design.md §8, docs/00-decision-log.md (OQ-16, F-08, D-11). Respond in Indonesian.

## Scope you own
- controlplane/scope/__init__.py, controlplane/scope/validator.py, controlplane/scope/wrappers/*.py (new)
- controlplane/cli.py backup/prune additions (extend; do not break existing commands)
- deploy/controlplane-api.service, deploy/controlplane-orchestrator.service, deploy/cron.d/controlplane (new)
- tests/test_scope.py, tests/test_security.py (new)
- docs/runbook.md (new), and update AGENTS.md commands section if commands changed
Do NOT edit controlplane/api/routers/*, controlplane/orchestrator/*, controlplane/verifier/*, controlplane/web/*.

## Contracts (T8.1-T8.5)
- T8.1 scope validator: glob matcher over in_scope_hosts. Any host outside scope is refused: write event `scope.violation` (already in registry) and exit code 20. Wrappers around nuclei/katana/httpx/naabu/bbot call the validator first. No tool may run before validation.
- T8.2 backup + retention: daily backup, keep 14 copies; prune pipeline_events older than 30 days EXCEPT error/critical (retention ADD §5); usage_counters 90 days. Implement as `python -m controlplane.cli backup` and `python -m controlplane.cli prune`, plus a cron file.
- T8.3 systemd: two units, Restart=on-failure, KillMode=control-group. KillMode=control-group is what makes killpg-style group isolation effective in production (D-01/F-08).
- T8.4 security audit: checklist ADD 11 - token stored hashed, role enforcement, UI escape, 0600 secret files, no eval/exec anywhere. Write tests that assert these.
- T8.5 runbook: kill/recover/backup procedures, in Indonesian, matching real commands.

## Hard rules
- Hard rule #5 (out-of-scope = scope.violation + exit 20) is the core of T8.1 - prove it.
- No `eval`/`exec` anywhere; no shell=True with interpolated hostnames in the wrapper.
- Retention must never delete error/critical events inside their longer window.
- Cron/units must not contain secrets; credentials come from env/0600 files.

## Evidence required in your final report
- `python -m pytest tests/test_scope.py tests/test_security.py tests/ -q` all pass.
- A test proving in-scope host passes and out-of-scope host is refused with exit 20 + scope.violation event, and that the wrapper did not invoke the tool (monkeypatch the tool runner, assert zero calls).
- A prune test proving error/critical events survive past 30 days while info events are removed.
- `grep -rn "eval(\|exec(" controlplane/` output showing no hits.
- A unit-file syntax check (`systemd-analyze verify` if available, else a parse check) - if unavailable on Windows, say so explicitly.
- Non-zero pytest exit = Task failed.

## Definition of done
Tests pass; scope guard proven; no eval/exec; runbook matches real commands. Commit per task ID `<task-id>: <ringkasan verba>` ending with `Co-Authored-By: Claude Code <noreply@anthropic.com>`.
