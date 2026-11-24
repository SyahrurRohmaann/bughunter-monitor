"""Router usage: agregasi window dari usage_counters (T2.8, D-11).

`limit` opsional — nilai numerik gateway 9router belum ada `[OPEN: OQ-3]`.
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from controlplane.api import auth
from controlplane.api.schemas import UsageOut

router = APIRouter()


@router.get("/api/usage", tags=["telemetry"])
def usage(request: Request):
    auth.require_role(request.state.token_row, auth.READ)
    con = _db()
    row = con.execute(
        "SELECT COALESCE(SUM(tokens_in),0) AS ti, COALESCE(SUM(tokens_out),0) AS to,"
        " COALESCE(SUM(requests),0) AS req FROM usage_counters"
    ).fetchone()
    return UsageOut(window="1d", tokens_in=int(row["ti"]), tokens_out=int(row["to"]),
                    requests=int(row["req"]), limit=None)


def _db():
    from controlplane.db.conn import get_conn
    return get_conn()
