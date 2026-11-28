"""Router discovery kandidat target (migrasi 006).

- POST /api/targets/discover  (operator): ingest feed + triage probe murah.
  Semua sumber mati -> 503, queue kandidat utuh.
- GET  /api/targets/candidates (read): kandidat eligible terperingkat.
- POST /api/targets/candidates/{slug}/schedule-intel (operator): deep intel
  top-N + TTL.
- POST /api/targets/candidates/{slug}/import (operator): satu-satunya jalur
  kandidat -> tabel targets (transisi via state machine, aturan keras #3).
"""

from __future__ import annotations

import json

from fastapi import APIRouter, Request

from controlplane.api import auth
from controlplane.api.errors import APIError
from controlplane.db.conn import get_conn
from controlplane.db.queries import insert_event
from controlplane.orchestrator import discovery

router = APIRouter()


def _serialize_candidate(row) -> dict:
    c = dict(row)
    for key in ("in_scope_hosts", "scope_items", "intel_out_of_scope"):
        if c.get(key):
            try:
                c[key] = json.loads(c[key])
            except ValueError:
                c[key] = None
    # intel_policy_md bisa 200 KB — kirim panjang + preview, bukan seluruh teks
    md = c.pop("intel_policy_md", None)
    c["intel_policy_len"] = len(md) if md else 0
    c["intel_policy_preview"] = (md[:500] if md else None)
    return c


@router.post("/api/targets/discover", tags=["targets"], status_code=200)
def discover_targets(request: Request, body: dict | None = None):
    operator = auth.require_role(request.state.token_row, auth.OPERATOR)
    con = get_conn()
    min_bounty = float((body or {}).get("min_bounty") or discovery.MIN_BOUNTY_DEFAULT)
    probe_limit = int((body or {}).get("probe_limit") or 12)
    run_id = discovery.start_run(con)
    try:
        added, sources = discovery.ingest(con, min_bounty=min_bounty)
    except discovery.DiscoveryUnavailable as exc:
        discovery.finish_run(con, run_id, 0, 0, [], error=str(exc))
        raise APIError(503, "discovery_unavailable", str(exc)) from exc
    summary = discovery.triage(con, run_id, limit=probe_limit)
    discovery.finish_run(con, run_id, added, len(sources), summary["skipped"])
    insert_event(con, agent_id=auth.token_name(operator), event_type="discovery.run",
                 severity="info", payload={"run_id": run_id, "added": added,
                                           "sources": sources,
                                           "counts": summary["counts"]})
    con.commit()
    return {"run_id": run_id, "added": added, "sources_ok": sources,
            "probe": summary["counts"], "skipped": summary["skipped"]}


@router.get("/api/targets/candidates", tags=["targets"])
def list_candidates(request: Request, limit: int = 50, offset: int = 0):
    auth.require_role(request.state.token_row, auth.READ)
    con = get_conn()
    ranked = discovery.rank_pool(con)
    total = len(ranked)
    page = ranked[offset:offset + limit]
    return {"items": [_serialize_candidate(r) for r in page], "total": total}


@router.post("/api/targets/candidates/{slug}/schedule-intel", tags=["targets"])
def schedule_intel(request: Request, slug: str | None = None, top_n: int = 5):
    operator = auth.require_role(request.state.token_row, auth.OPERATOR)
    con = get_conn()
    if slug:
        try:
            discovery.fetch_intel(con, slug)
        except RuntimeError as exc:
            raise APIError(502, "intel_fetch_failed", str(exc)) from exc
        return {"fetched": [slug]}
    done = discovery.schedule_top_intel(con, top_n=top_n)
    insert_event(con, agent_id=auth.token_name(operator), event_type="discovery.intel",
                 severity="info", payload={"fetched": done})
    con.commit()
    return {"fetched": done}


@router.post("/api/targets/candidates/{slug}/import", tags=["targets"], status_code=201)
def import_candidate(request: Request, slug: str):
    operator = auth.require_role(request.state.token_row, auth.OPERATOR)
    con = get_conn()
    try:
        result = discovery.import_candidate(con, slug,
                                            actor=auth.token_name(operator))
    except LookupError as exc:
        raise APIError(404, "not_found", str(exc)) from exc
    except ValueError as exc:
        raise APIError(409, "candidate_not_importable", str(exc)) from exc
    insert_event(con, agent_id=auth.token_name(operator),
                 event_type="discovery.imported", severity="info",
                 payload={"slug": slug, **result})
    con.commit()
    return result
