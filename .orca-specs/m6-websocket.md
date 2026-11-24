# Task: M6 WebSocket /ws (auth, tail, resume, backpressure)

Repo: D:\Project Web\bughunter-monitor (Python 3.12, FastAPI, SQLite WAL). Read docs/02-technical-design.md §6, docs/04-api-spec.md WS section, docs/00-decision-log.md F-05. Respond in Indonesian.

## Scope you own
- controlplane/api/ws.py (new)
- tests/test_ws.py (new)
Register the router in controlplane/api/main.py with EXACTLY these two edits and no others:
1. Add `ws` to the existing routers import line (alphabetical: `..., targets, usage, ws`).
2. Add `app.include_router(ws.router)` immediately after the last existing `include_router` line.
Do NOT touch the auth middleware, the CORS block, or any exception handler in main.py. Do NOT edit anything else under controlplane/api, controlplane/db, controlplane/orchestrator, controlplane/web.
Note: Starlette's `@app.middleware("http")` does NOT apply to websocket scope, so your /ws auth must be done inside the WS endpoint itself against the token (query param or first message), not by relying on the HTTP middleware.

## Contracts (T6.1-T6.4)
- T6.1: /ws requires auth token; no valid auth within 5 seconds -> close code 4401. Server sends hello; client/server ping-pong with 20 s interval.
- T6.2: tail pipeline_events every 500 ms for rows with id > last_id; broadcast to subscribers. DB is the single source of truth, no broker (F-05).
- T6.3: subscribe/resume: client may resume from `since_id`; backlog up to 500 events; if the outgoing queue exceeds 1000 messages, close the connection.
- T6.4: tests prove an event is delivered in < 2 s and that resume loses no events.

## Hard rules
- Reuse existing auth: controlplane/api/auth.py (verify_token / require_role equivalents). Do not invent a second auth path.
- Read events via controlplane/db/queries.py serialize_event; do not hand-roll payload shapes.
- Do not write to pipeline_events from the WS module (append-only, hard rule #8).
- No polling loops that busy-spin; a 500 ms sleep/tail is required.

## Evidence required in your final report
- `python -m pytest tests/test_ws.py tests/ -q` all pass.
- A test that an unauthenticated socket is closed with 4401 within ~5 s.
- A measured latency assertion (< 2 s) and a resume test asserting zero gaps in ids.
- A backpressure test that queue > 1000 closes the socket.
- Non-zero pytest exit = Task failed.

## Definition of done
Tests pass; router mounted once; no duplicate auth path. Commit per task ID `<task-id>: <ringkasan verba>` ending with `Co-Authored-By: Claude Code <noreply@anthropic.com>`.
