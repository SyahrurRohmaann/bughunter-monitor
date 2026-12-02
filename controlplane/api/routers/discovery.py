"""Router discovery kandidat target (migrasi 006).

- POST /api/targets/discover  (operator): ingest feed + triage probe murah.
  Semua sumber mati -> 503, queue kandidat utuh.
- GET  /api/targets/candidates (read): kandidat eligible terperingkat.
- POST /api/targets/candidates/{slug}/schedule-intel (operator): deep intel
  top-N + TTL.
- POST /api/targets/candidates/{slug}/import (operator): satu-satunya jalur
  kandidat -> tabel targets (transisi via state machine, aturan keras #3).
- GET  /api/discovery/prompts (read): kategori + preview template (N17).
- POST /api/discovery/prompts (operator): upsert blok kategori (N17).
"""

from __future__ import annotations

import json

from fastapi import APIRouter, Request

from controlplane.api import auth
from controlplane.api.errors import APIError
from controlplane.db.conn import get_conn
from controlplane.db.queries import insert_event
from controlplane.orchestrator import discovery, discovery_prompts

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
    # N17: kategori opsional. Bila dikirim dan tidak ada blok di DB (dan
    # tidak ada template universal), tetap diterima — render fallback
    # universal dengan hints kosong, TIDAK 422 (TN17.4).
    category = str(body.get("category") or "").strip().lower() or None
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
    if platform not in discovery.FEED_PLATFORMS:
        raise APIError(422, "platform_not_supported",
                       f"platform {platform} belum punya feed discovery otomatis",
                       {"supported": discovery.FEED_PLATFORMS})
    run_id = discovery.start_run(con, provider_id=provider_id, model_id=model_id,
                                 platform=platform)
    try:
        added, sources = discovery.ingest(con, min_bounty=min_bounty, platform=platform)
    except discovery.DiscoveryUnavailable as exc:
        discovery.finish_run(con, run_id, 0, 0, [], error=str(exc))
        raise APIError(503, "discovery_unavailable", str(exc)) from exc
    # Triage seluruh antrean (lintas platform): kandidat lama platform lain
    # yang masih 'new' juga diprobe, supaya satu run tidak meninggalkan mereka.
    summary = discovery.triage(con, run_id, limit=probe_limit)
    # N17 (TN17.3): setelah ingest + triage, bila provider+model tersedia
    # (parameter wizard ATAU role_settings.triage) -> LLM usulkan kandidat.
    # Kandidat sudah lolos filter scope validator di dalam; kegagalan
    # provider tidak menggagalkan run (jalur feed tetap sukses).
    llm: dict = {"skipped": "role_triage_not_set"}
    if provider_id and model_id:
        llm = discovery.llm_suggest_candidates(
            con, run_id, platform, category, provider_id, model_id)
    else:
        llm = discovery.llm_suggest_candidates(
            con, run_id, platform, category, "", "")
    discovery.finish_run(con, run_id, added, len(sources), summary["skipped"])
    insert_event(con, agent_id=auth.token_name(operator), event_type="discovery.run",
                 severity="info", payload={"run_id": run_id, "added": added,
                                           "sources": sources,
                                           "counts": summary["counts"],
                                           "category": category,
                                           "llm_added": llm.get("added", 0),
                                           "llm_rejected_scope": llm.get("rejected_scope", 0),
                                           "llm_skipped": llm.get("skipped")})
    con.commit()
    return {"run_id": run_id, "added": added, "sources_ok": sources,
            "probe": summary["counts"], "skipped": summary["skipped"],
            "llm": {"added": llm.get("added", 0),
                    "rejected_scope": llm.get("rejected_scope", 0),
                    **({"skipped": llm["skipped"]} if llm.get("skipped") else {})}}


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
    except RuntimeError as exc:
        # fetch_intel on-demand gagal (timeout/5xx ke URL policy): kandidat
        # belum hilang, operator bisa retry — 502 eksplisit, bukan 500 mentah.
        con.rollback()
        raise APIError(502, "intel_fetch_failed", str(exc)) from exc
    insert_event(con, agent_id=auth.token_name(operator),
                 event_type="discovery.imported", severity="info",
                 payload={"slug": slug, **result})
    con.commit()
    return result


# --- N17: prompt discovery (kategori + template) --------------------------------

@router.get("/api/discovery/prompts", tags=["discovery"])
def list_discovery_prompts(request: Request):
    auth.require_role(request.state.token_row, auth.READ)
    con = get_conn()
    rows = con.execute(
        "SELECT category, template, is_universal FROM discovery_prompts"
        " ORDER BY is_universal DESC, category ASC").fetchall()
    items = [{"category": r["category"], "template": (r["template"] or "")[:300],
              "is_universal": bool(r["is_universal"])} for r in rows]
    return {"items": items, "categories": discovery_prompts.list_categories(con)}


@router.post("/api/discovery/prompts", tags=["discovery"])
def upsert_discovery_prompt(request: Request, body: dict | None = None):
    operator = auth.require_role(request.state.token_row, auth.OPERATOR)
    con = get_conn()
    body = body or {}
    category = str(body.get("category") or "").strip().lower()
    template = str(body.get("template") or "")
    if not category:
        raise APIError(422, "category_required",
                       "category wajib (blok kategori; universal di-seed sistem)")
    if not template.strip():
        raise APIError(422, "template_empty", "template tidak boleh kosong")
    # Dry-run render dengan template baru (guard placeholder tersisa, D-18):
    # placeholder yang tidak dikenal -> 422 sebelum tersimpan.
    from controlplane.orchestrator.discovery_prompts import (
        _KNOWN,
        _PLACEHOLDER_RE,
    )
    leftover = [m for m in _PLACEHOLDER_RE.findall(template) if m not in _KNOWN]
    if leftover:
        raise APIError(422, "unknown_placeholder",
                       f"placeholder tidak dikenal: {', '.join(sorted(set(leftover)))}",
                       {"known": sorted(_KNOWN)})
    from controlplane.db.conn import now_utc
    now = now_utc()
    existing = con.execute(
        "SELECT id FROM discovery_prompts WHERE category = ?", (category,)).fetchone()
    if existing is None:
        con.execute(
            "INSERT INTO discovery_prompts (id, category, template, is_universal,"
            " created_at, updated_at) VALUES (?, ?, ?, 0, ?, ?)",
            (f"cat-{category}", category, template, now, now))
    else:
        con.execute(
            "UPDATE discovery_prompts SET template = ?, updated_at = ?"
            " WHERE category = ?", (template, now, category))
    insert_event(con, agent_id=auth.token_name(operator),
                 event_type="settings.changed", severity="info",
                 payload={"scope": "discovery_prompts", "category": category,
                          "action": "upsert"})
    con.commit()
    return {"category": category, "updated": existing is not None}
