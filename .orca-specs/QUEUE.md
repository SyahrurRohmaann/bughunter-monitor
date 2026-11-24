# Orca run queue — run_cd8c4cd2764d

Rule: exactly ONE claude-lane builder live at a time (gateway caps 5 in-flight; see memory
claude-code-builder-concurrency-1). Model: let Orca pick (fallback chain now resolves to
rv/deepseek-ai/DeepSeek-V4.1-Flash-1017). Reviewer/tester use agent=opencode with
--model 9router/ag/gemini-3.8-flash-high (different provider lane).

| # | Task | Agent | Worktree | Status |
|---|---|---|---|---|
| 1 | task_6418f22a881b M4 orchestrator | claude | current | dispatched ctx_7539191def79 |
| 2 | task_5e05c20f2bad M5 verifier | claude | new-child m5-verifier | ready, launch after M4 settles |
| 3 | task_666b11e66cbe M6 WebSocket | claude | new-child m6-ws | ready, launch after M5 settles |
| 4 | task_dea356b30c46 M7 SPA | claude | new-child m7-web | ready, launch after M6 settles |
| 5 | task_c37ebfca7749 M8 hardening | claude | new-child m8-hardening | ready, launch after M7 settles |
| 6 | task_cf5e02a2130e Review | opencode | current after merges | pending deps |
| 7 | task_edbc177c7d5a Test | opencode | current after merges | pending deps |

## Coordinator steps after each builder settles
1. Read worker report; verify evidence (pytest summary, py_compile) yourself for gaps only.
2. Merge its worktree into main: `git -C <worktree> add -A && commit`, then
   `git merge --no-ff <branch>` from main folder. Resolve main.py conflicts by hand
   (M6 adds 2 lines, M7 adds 2 disjoint hunks).
3. Start the next task from this table.
4. After #5 merges: reopen review+test deps if needed, start #6 (opencode), then #7.
5. Report to user per task: outcome, evidence, blockers.

## Never
- Do not start 2 claude-lane workers. Do not retry a failed dispatch more than once
  without telling the user (breaker after 3).
- Do not `orchestration reset`.
