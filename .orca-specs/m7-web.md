# Task: M7 frontend SPA React/Vite served from /

Repo: D:\Project Web\bughunter-monitor (backend FastAPI port 8791; API is done through M4). Read docs/control_plane_web_app_specification.md and docs/04-api-spec.md. Respond in Indonesian.

## Scope you own
- controlplane/web/ (new): React + Vite scaffold, src/Header.tsx, src/Kanban.tsx, src/GateModal.tsx, src/Triage.tsx, src/LogStream.tsx, src/api.ts, src/ws.ts, vite config
- controlplane/web/e2e/ (new, Playwright optional but preferred)
- controlplane/api/main.py: EXACTLY TWO edits, both inside create_app() and both at the very END of the function (after all include_router calls):
  1. Extend the auth middleware's public-path bypass from `request.url.path == "/healthz"` to also allow the SPA shell (e.g. `path in ("/healthz", "/")` plus any `/assets/...` static path and SPA fallback). Keep `/api/*` fully authenticated - do NOT make the API public.
  2. Mount the built SPA: `app.mount("/", StaticFiles(directory="controlplane/web/dist", html=True), name="web")` guarded so the app still starts when `dist/` is absent (log a warning instead of crashing).
  Do NOT change any other middleware, handler, or route.
Do NOT edit controlplane/api/routers/*, controlplane/db/*, controlplane/orchestrator/*, controlplane/verifier/*.

## Contracts (T7.1-T7.7)
- T7.1: build output served from `/`; same-origin, no CORS needed.
- T7.2: global control header: orchestrator status, kill switch dialog requiring the operator to type KILL, pause/drain toggles, usage display. Use the existing /api/control/switch and /api/usage endpoints - read docs/04-api-spec.md for exact shapes; do not invent endpoints.
- T7.3: Kanban with 5 columns driven by WS state (no polling): queued, active, blocked, completed, quarantined. Card shows progress_pct, attempt n/max, gate badge.
- T7.4: Gate modal, dynamic form per gate_name; sensitive fields masked.
- T7.5: Triage deck split view: markdown left, raw request/response right; actions respect role.
- T7.6: Log stream: 2000-line memory cap, severity filter, autoscroll, reconnect+resume from last id.
- T7.7: E2E browser flow claim -> gate -> resolve -> complete runs.

## Hard rules
- Frontend must NEVER render a secret: run any raw payload through the same redaction markers the backend uses; masked fields show as dots/`<redacted>`.
- HTML escaping: no dangerouslySetInnerHTML with untrusted finding content unless sanitized (markdown renderer configured safe).
- No second source of truth: connect to /ws, do not poll /api/events on a timer for the Kanban.
- Do not change backend contracts; if an endpoint is missing, report it instead of inventing it.

## Evidence required in your final report
- `npm run build` succeeds and the build output is present under controlplane/web/dist.
- `python -m pytest tests/ -q` still passes (backend untouched).
- Start the app (`python -m controlplane.cli api`) and prove `/` serves index.html (curl shows the HTML, not a 404).
- E2E: either a passing Playwright run, or a documented manual curl-level proof of the 4-step flow using API calls that the UI issues. If browser E2E cannot run in this environment, say so explicitly and give the exact command the user should run - do not claim it passed.
- Non-zero build = Task failed.

## Definition of done
Build passes, `/` serves the SPA, no secrets rendered, WS-driven Kanban. Commit per task ID `<task-id>: <ringkasan verba>` ending with `Co-Authored-By: Claude Code <noreply@anthropic.com>`.
