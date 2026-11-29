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
    body = body or {}
    min_bounty = float(body.get("min_bounty") or discovery.MIN_BOUNTY_DEFAULT)
    probe_limit = int(body.get("probe_limit") or 12)
    provider_id = body.get("provider_id") or None
    model_id = body.get("model_id") or None
    platform = str(body.get("platform") or "bugcrowd").lower()
    # Model HARUS terdaftar di katalog provider (F-37) — cegah run mahal
    # dengan model yang salah ketik. Body lama tanpa model tetap diterima.
    if model_id is not None:
        if not provider_id:
            raise APIError(422, "provider_required", "provider_id wajib bila model_id dikirim")
        known = con.execute(
            "SELECT 1 FROM model_catalog WHERE provider_id = ? AND model_id = ?",
            (provider_id, model_id)).fetchone()
        if known is None:
            raise APIError(422, "model_not_registered",
                           f"model {model_id} tidak terdaftar untuk provider {provider_id}")
    if platform not in discovery.SUPPORTED_PLATFORMS:
        raise APIError(422, "platform_not_supported",
                       f"platform {platform} belum didukung discovery",
                       {"supported": discovery.SUPPORTED_PLATFORMS})
    run_id = discovery.start_run(con, provider_id=provider_id, model_id=model_id,
                                 platform=platform)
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
