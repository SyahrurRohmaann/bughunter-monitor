"""WebSocket ``/ws`` (TN4.1–TN4.5, 04-api-spec.md §6).

Kenapa auth di dalam endpoint: `@app.middleware("http")` **tidak** berjalan
untuk scope ``websocket`` di Starlette. Kalau kita mengandalkan middleware,
``/ws`` akan terbuka tanpa token. Jadi token diverifikasi di endpoint sendiri.

Kontrak:
- Tanpa auth valid dalam ``AUTH_TIMEOUT_S`` (5 dtk) → tutup kode **4401**.
- Server mengirim ``hello {last_event_id}`` setelah auth.
- Tail ``pipeline_events`` dengan ``id > last_id`` tiap ``TAIL_INTERVAL_S``
  (500 ms); DB adalah SSOT, tanpa broker (F-05).
- ``resume {since_id}`` mengirim backlog maksimal ``BACKLOG_MAX`` (500).
- Antrean keluar > ``QUEUE_MAX`` (1000) → tutup koneksi (klien terlalu lambat).
- ``ping`` tiap ``PING_INTERVAL_S`` (20 dtk).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from controlplane.api import auth
from controlplane.db.conn import get_conn
from controlplane.db.queries import serialize_event

router = APIRouter()

AUTH_TIMEOUT_S = float(os.environ.get("CP_WS_AUTH_TIMEOUT_S", "5"))
TAIL_INTERVAL_S = float(os.environ.get("CP_WS_TAIL_S", "0.5"))
PING_INTERVAL_S = float(os.environ.get("CP_WS_PING_S", "20"))
BACKLOG_MAX = int(os.environ.get("CP_WS_BACKLOG_MAX", "500"))
QUEUE_MAX = int(os.environ.get("CP_WS_QUEUE_MAX", "1000"))

CLOSE_UNAUTHORIZED = 4401
CLOSE_SLOW_CONSUMER = 1008


def _last_event_id() -> int:
    row = get_conn().execute("SELECT COALESCE(MAX(id), 0) AS m FROM pipeline_events").fetchone()
    return int(row["m"] or 0)


def _events_since(since_id: int, limit: int) -> list[dict]:
    """Ambil event dengan id > since_id, urut naik. DB SSOT, tanpa broker."""
    rows = get_conn().execute(
        "SELECT * FROM pipeline_events WHERE id > ? ORDER BY id ASC LIMIT ?",
        (since_id, limit),
    ).fetchall()
    out = []
    for row in rows:
        event = serialize_event(row)
        out.append(event)
    return out


def _authenticate_ws(token: str | None):
    if not token:
        return None
    try:
        return auth.authenticate(token)
    except Exception:  # noqa: BLE001 - DB sibuk bukan alasan membuka akses
        return None


async def _send_json(ws: WebSocket, payload: dict) -> None:
    await ws.send_text(json.dumps(payload, ensure_ascii=False))


def _parse_since(raw: str | None) -> tuple[int, bool]:
    """``(since_id, explicit)`` dari query string.

    ``explicit`` membedakan "klien minta dari awal" (``since_id=0``) dari
    "klien tidak mengirim since_id". Query kosong/ tidak valid = tidak eksplisit,
    supaya klien tidak tiba-tiba menerima 500 event karena typo.
    """
    if raw is None or raw == "":
        return 0, False
    try:
        return max(0, int(raw)), True
    except ValueError:
        return 0, False


async def _wait_for_auth(ws: WebSocket) -> tuple[str | None, int]:
    """Tunggu token dari query atau pesan pertama.

    Return ``(token, since_id)``. ``token=None`` berarti gagal auth.
    """
    token = ws.query_params.get("token")
    since_id, _explicit = _parse_since(ws.query_params.get("since_id"))

    if token:
        return token, since_id

    try:
        message = await asyncio.wait_for(ws.receive_text(), timeout=AUTH_TIMEOUT_S)
    except (asyncio.TimeoutError, WebSocketDisconnect):
        return None, since_id

    try:
        data = json.loads(message)
    except json.JSONDecodeError:
        return None, since_id
    if isinstance(data, dict) and data.get("type") == "auth":
        value = data.get("token")
        if isinstance(value, str):
            return value, since_id
    return None, since_id


class _Backpressure(Exception):
    """Antrean keluar penuh: klien terlalu lambat."""


class Outbox:
    """Antrean keluar berbatas. Melebihi ``maxsize`` = putus klien.

    Ini disengaja: klien yang tidak sanggup mengikuti lebih baik diputus dan
    resume dari ``since_id`` daripada membuat server menahan memori tanpa batas.
    """

    def __init__(self, maxsize: int = QUEUE_MAX):
        self.maxsize = maxsize
        self._queue: asyncio.Queue[str] = asyncio.Queue(maxsize=maxsize)

    @property
    def qsize(self) -> int:
        return self._queue.qsize()

    async def put(self, item: str) -> None:
        if self._queue.full():
            raise _Backpressure()
        await self._queue.put(item)

    async def get(self) -> str:
        return await self._queue.get()


async def _auth_or_close(ws: WebSocket):
    token, since_id = await _wait_for_auth(ws)
    row = _authenticate_ws(token)
    if row is None:
        await ws.close(code=CLOSE_UNAUTHORIZED)
        return None
    return row, since_id


async def _producer(ws: WebSocket, outbox: Outbox, state: dict) -> None:
    """Tail DB tiap TAIL_INTERVAL_S dan taruh event baru di outbox."""
    while True:
        await asyncio.sleep(TAIL_INTERVAL_S)
        if state.get("paused"):
            continue
        batch = _events_since(state["last_id"], BACKLOG_MAX)
        for event in batch:
            state["last_id"] = max(state["last_id"], int(event["id"]))
            await outbox.put(json.dumps({"type": "event", "data": event}, ensure_ascii=False))
        # Panel run: kirim ringkasan run aktif bila berubah (TN4.4).
        snapshot = _run_snapshot()
        if snapshot and snapshot != state.get("run_snapshot"):
            state["run_snapshot"] = snapshot
            await outbox.put(json.dumps({"type": "state", "entity": "run",
                                         "data": snapshot}, ensure_ascii=False))


async def _consumer(ws: WebSocket, outbox: Outbox) -> None:
    while True:
        item = await outbox.get()
        await ws.send_text(item)


async def _pinger(ws: WebSocket, outbox: Outbox) -> None:
    while True:
        await asyncio.sleep(PING_INTERVAL_S)
        await outbox.put(json.dumps({"type": "ping"}))


async def _reader(ws: WebSocket, state: dict) -> None:
    """Baca pesan klien: subscribe / resume / pong."""
    while True:
        raw = await ws.receive_text()
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(data, dict):
            continue
        kind = data.get("type")
        if kind == "resume":
            try:
                since = int(data.get("since_id") or 0)
            except (TypeError, ValueError):
                since = 0
            if since > 0:
                # Backlog dibatasi; sisanya lewat REST /api/events.
                state["last_id"] = min(state["last_id"] or since, since)
            continue
        if kind == "subscribe":
            filters = data.get("filters") or {}
            state["filters"] = filters if isinstance(filters, dict) else {}
            continue
        # ping/pong: abaikan dengan tenang.


def _run_snapshot() -> dict | None:
    """Ringkasan satu run aktif untuk panel (tanpa polling di klien)."""
    con = get_conn()
    row = con.execute(
        "SELECT id, target_id, status, last_heartbeat_at FROM worker_runs"
        " WHERE status = 'running' ORDER BY started_at DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return None
    step_row = con.execute(
        "SELECT COUNT(*) AS n FROM agent_messages WHERE run_id = ?", (row["id"],)
    ).fetchone()
    tool_row = con.execute(
        "SELECT tool_name FROM tool_invocations WHERE run_id = ? ORDER BY seq DESC LIMIT 1",
        (row["id"],),
    ).fetchone()
    return {
        "run_id": row["id"],
        "target_id": row["target_id"],
        "status": row["status"],
        "step": int(step_row["n"] or 0),
        "last_tool": tool_row["tool_name"] if tool_row else None,
    }


@router.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await ws.accept()

    authorized = await _auth_or_close(ws)
    if authorized is None:
        return
    _row, since_id = authorized
    _since, explicit_since = _parse_since(ws.query_params.get("since_id"))

    state = {"last_id": since_id if explicit_since else _last_event_id(),
             "filters": {}, "paused": False, "run_snapshot": None}

    await _send_json(ws, {"type": "hello", "last_event_id": state["last_id"]})
    if explicit_since:
        backlog = _events_since(since_id, BACKLOG_MAX)
        for event in backlog:
            state["last_id"] = max(state["last_id"], int(event["id"]))
            await _send_json(ws, {"type": "event", "data": event})

    outbox = Outbox()
    tasks = [
        asyncio.create_task(_producer(ws, outbox, state)),
        asyncio.create_task(_consumer(ws, outbox)),
        asyncio.create_task(_pinger(ws, outbox)),
        asyncio.create_task(_reader(ws, state)),
    ]
    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        for task in done:
            if task.cancelled():
                continue
            exc = task.exception()
            if isinstance(exc, _Backpressure):
                await ws.close(code=CLOSE_SLOW_CONSUMER)
                return
            if isinstance(exc, WebSocketDisconnect):
                return
    except WebSocketDisconnect:
        return
    finally:
        for task in tasks:
            task.cancel()
            # BaseException, bukan Exception: menunggu task yang dibatalkan
            # memunculkan ``CancelledError`` (turunan BaseException). Dengan
            # ``suppress(Exception)`` exception itu lolos keluar endpoint setiap
            # kali klien disconnect normal.
            with contextlib.suppress(BaseException):
                await task
