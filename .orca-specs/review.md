# Task: REVIEW the M4-M8 work (read-only reviewer)

You are the reviewer. Do NOT modify product code. You may write exactly one file: docs/review-report.md.

Repo: D:\Project Web\bughunter-monitor. The five build tasks (M4 orchestrator, M5 verifier, M6 WebSocket, M7 frontend, M8 hardening) have finished and their branches are merged into your worktree. First run `git log --oneline -20` and `git diff <baseline>..HEAD --stat` to see what changed. Baseline commit is the one titled "chore: baseline before M5-M8 orchestration".

## Ground truth to review against
- AGENTS.md §4 hard rules (8 of them) - these are reject conditions, not style.
- docs/00-decision-log.md, especially F-12..F-16 (breaker contract, RoleError 403, events commit, worker profile, SPA auth bypass).
- docs/02-technical-design.md §4 state machine and §3.1-3.5 sequences.
- docs/04-api-spec.md and docs/openapi.yaml for API contracts.

## What to look for, in priority order
1. HARD-RULE VIOLATIONS (Critical): direct `UPDATE ... SET status` outside db/transitions.py; flat-file state (targets.json/state.json/marker files); spawn without start_new_session=True; kill by name (pkill -f/killall); a finding reaching `valid` without proof+raw_rr; any tool/request against a host outside in_scope_hosts; secrets in logs/DB/docs; ad-hoc DDL; LLM replacing the deterministic toolchain.
2. REAL BUGS: wrong state transitions, missing commit (the `database is locked` class of bug), unhandled exception paths that produce 500 instead of the specified 4xx, race conditions in claim/kill, WS resume gaps, auth bypass wider than the SPA shell (`/api/*` must stay authenticated).
3. CONTRACT DRIFT: endpoint/schema/status-code mismatches vs 04-api-spec.md; event_type not in registry.py; tests that assert the wrong thing or were weakened to pass.
4. TEST QUALITY: tests that cannot fail (no assertion), tests skipped without a documented reason, tests that mock the thing under test.

## Rules for you
- Verify every finding before reporting it. Read the actual code path. A finding you cannot point to file:line is not a finding.
- Do NOT weaken or edit tests to make the build look green.
- If the build is broken (tests fail), say so plainly with the output - do not describe it as a minor issue.
- You may run read-only commands: pytest, git diff/log, grep, python -c probes. Do not commit to product files.

## Deliverable: docs/review-report.md
Structure:
- Verdict: PASS / PASS-WITH-FIXES / FAIL, one line.
- Critical findings: each with file:line, the hard rule or contract broken, a concrete failure scenario, and the minimal fix.
- Non-critical findings: same fields, ordered by severity.
- Test-quality findings.
- What you verified and found correct (so the user knows the coverage, briefly).
Then report the verdict and the Critical list in your final message. Use severity labels consistently: Critical = must fix before shipping; Major = should fix; Minor = note.
