"""FastAPI app + auth middleware (T2.2).

Matriks peran diuji: 401 tanpa token, 403 role salah, 401 token dicabut.
`/healthz` publik. CORS same-origin saja (02-technical-design.md §7).
"""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from controlplane.api import auth as auth_pkg
from controlplane.api import ws as ws_routes
from controlplane.api.auth import RoleError
from controlplane.api.errors import APIError
from controlplane.api.routers import (
    areas,
    auth,
    control,
    discovery,
    events,
    findings,
    gate,
    providers,
    runs,
    settings,
    system,
    targets,
    usage,
)
from controlplane.db.conn import get_conn
from controlplane.db.migrate import migrate
from controlplane.db.seed import seed_switches


def create_app() -> FastAPI:
    app = FastAPI(title="Bughunter Monitor Control Plane", version="0.1.0")

    # CORS same-origin saja (ADD 8.1).
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:8791", "http://localhost:8791"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def auth_middleware(request: Request, call_next):
        # F-16: shell SPA boleh dimuat tanpa token; /api/* dan /ws tetap wajib.
        # N18: /api/auth/login publik (menukar kredensial password dengan
        # session token); /api/auth/password & /api/auth/me tetap wajib token.
        path = request.url.path
        if path == "/healthz" or path == "/api/auth/login" or (
                not path.startswith("/api/") and not path.startswith("/ws")):
            return await call_next(request)
        header = request.headers.get("authorization", "")
        token = header[7:] if header.startswith("Bearer ") else None
        try:
            token_row = auth_pkg.authenticate(token)
        except Exception:
            token_row = None
        request.state.token_row = token_row
        if token_row is None:
            return _error(401, "unauthorized", "token tidak ada atau tidak valid")
        response = await call_next(request)
        return response

    @app.exception_handler(APIError)
    async def api_error_handler(_request: Request, exc: APIError):
        return _error(exc.status_code, exc.code, exc.message, exc.details)

    @app.exception_handler(RoleError)
    async def role_error_handler(_request: Request, exc: RoleError):
        # Matriks peran (04-api-spec.md §1): 401 tanpa token, 403 role kurang.
        return _error(401 if exc.code == "unauthorized" else 403, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def validation_handler(_request: Request, exc: RequestValidationError):
        # Aturan keras #6: error Pydantic menyertakan `input` mentah, yang akan
        # membocorkan `api_key` di body 422. Buang `input` (dan `ctx` yang bisa
        # memantulkannya) — cukup type/loc/msg.
        details = [
            {k: v for k, v in err.items() if k in ("type", "loc", "msg")}
            for err in exc.errors()
        ]
        return _error(422, "validation_error", "body tidak lolos skema", {"errors": details})

    app.include_router(system.router)
    # Discovery didahulukan: /api/targets/candidates harus menang atas
    # wildcard GET /api/targets/{id} di router targets (urutan = prioritas).
    app.include_router(discovery.router)
    app.include_router(targets.router)
    app.include_router(areas.router)
    app.include_router(events.router)
    app.include_router(control.router)
    app.include_router(runs.router)
    app.include_router(usage.router)
    app.include_router(gate.router)
    app.include_router(findings.router)
    app.include_router(providers.router)
    app.include_router(settings.router)
    app.include_router(auth.router)
    app.include_router(ws_routes.router)

    # Serve the built SPA when dist exists; backend remains usable before npm build.
    dist = Path(__file__).resolve().parents[1] / "web" / "dist"
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=dist, html=True), name="web")
    else:
        logging.getLogger(__name__).warning("SPA dist tidak ditemukan di %s; frontend tidak dimount", dist)
    return app


def _error(status_code: int, code: str, message: str, details: dict | None = None) -> JSONResponse:
    body = {"error": {"code": code, "message": message}}
    if details:
        body["error"]["details"] = details
    return JSONResponse(status_code=status_code, content=body)


def boot() -> FastAPI:
    """Migrasi + seed saat startup (idiomatik M1; tanpa DDL ad-hoc runtime)."""
    migrate()
    seed_switches()
    get_conn().execute("SELECT 1")  # pastikan DB bisa dibaca
    return create_app()


app = boot()
