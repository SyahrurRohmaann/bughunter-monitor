# Task: TEST the M4-M8 work (independent tester)

You are the tester. You may add tests under tests/ and fix TEST-ONLY bugs. Do NOT change product code to make a test pass - if a product bug is real, report it as a blocking finding with the failing test that proves it.

Repo: D:\Project Web\bughunter-monitor. The five build tasks (M4 orchestrator, M5 verifier, M6 WebSocket, M7 frontend, M8 hardening) finished and merged into your worktree. Baseline commit: "chore: baseline before M5-M8 orchestration". Start with `git log --oneline -20`.

## Step 1 - run everything, record the truth
- `python -m pytest tests/ -q` (full suite)
- `python -m py_compile` over controlplane/
- If controlplane/web exists: `npm ci` (or `npm install`) then `npm run build` inside controlplane/web
- Record exact output. Do not summarize a failure as a pass.

## Step 2 - independent adversarial tests
Write tests that try to BREAK the system, not ones that confirm it works. At minimum:
- State machine: every illegal transition returns 409 and writes a `warn` event; no handler bypasses db/transitions.py.
- Scope guard: a host OUTSIDE in_scope_hosts is refused with exit 20 + `scope.violation`, and the underlying tool is NOT invoked (monkeypatch the runner, assert zero calls).
- Findings: `valid` without proof+raw_rr is impossible via API AND via direct DB write (CHECK).
- Concurrency: N threads claiming targets concurrently - each target claimed exactly once (extend the M4 race test to whatever claim path exists).
- Recovery: a running run with a dead pgid becomes orphaned on startup, exactly one `orchestrator.recovered` event.
- WS: unauthenticated socket closed 4401 within ~5s; resume from since_id loses no events; queue>1000 closes.
- Auth: every /api/* route rejects no-token with 401; a viewer cannot mutate; `/` shell may load without token but /api/* must not.
- Secrets: ingest a payload containing Authorization/JWT/AKIA/ghp_/sk- and assert the stored row contains no raw secret.

## Step 3 - timing/robustness
- Verify the claim of "< 2s WS event delivery" with a real measurement, not a fake sleep assertion.
- Run the full suite twice; flag any test that is order-dependent or flaky.

## Rules for you
- A test that cannot fail is worthless - every test must have a real assertion on behavior.
- Do not mark a product failure as skipped to get green. If something cannot run on Windows, skip it with an explicit reason string and list it in your report.
- New tests go in tests/ with clear names (test_m5_*, test_m6_*, test_m8_*, test_security_*).

## Deliverable: docs/test-report.md
- Verdict: PASS / PASS-WITH-GAPS / FAIL.
- Exact commands run and their results (paste the pytest summary line).
- Table of each adversarial scenario: what you tried, expected, actual, pass/fail.
- Failures with the failing test name and the product file:line responsible.
- Skipped tests and why.
- Gaps: behaviors you could not test and the exact reason.
Then report the verdict and failures in your final message. Non-zero final pytest exit with an unexplained failure = FAIL, say so.
