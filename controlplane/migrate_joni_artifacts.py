"""Migrasi artefak target-refill joni (targets.json lama) -> candidate_targets.

Sumber: profile joni hermes (arsip) ``cache/scratch/coordination/targets.json``.
Aturan:
- state='new', probe_state='unprobed' -> kandidat TIDAK masuk pool sampai
  di-triage/probe (koreksi review #1 migrasi 006). Tidak ada tulis ke `targets`.
- idempotent: upsert by slug; kandidat yang sudah ada tidak ditimpa (hanya
  melengkapi field kosong). source = 'hermes-joni-targets-json'.
- dry-run default. Gunakan --apply untuk menulis.
- audit trail lewat discovery_runs + pipeline_events (event 'discovery.run').

Usage:
    python -m controlplane.migrate_joni_artifacts /path/to/targets.json [--apply]
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from urllib.parse import urlparse

from controlplane.db.conn import get_conn
from controlplane.db.queries import insert_event
from controlplane.orchestrator import discovery

SOURCE = "hermes-joni-targets-json"


def canonical_slug(raw: str) -> str:
    slug = "".join(ch.lower() if ch.isalnum() else "-" for ch in (raw or "")).strip("-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug


def host_of(url: str) -> str | None:
    raw = (url or "").strip()
    if not raw:
        return None
    try:
        host = urlparse(raw if "://" in raw else f"//{raw}").hostname or ""
    except ValueError:
        return None
    host = host.lower().split("@")[-1]
    return host or None


def iter_entries(path: Path):
    data = json.loads(path.read_text(encoding="utf-8"))
    entries = data.get("entries") if isinstance(data, dict) else data
    if not isinstance(entries, list):
        raise ValueError("targets.json harus memuat 'entries': list")
    for entry in entries:
        if isinstance(entry, dict) and entry.get("slug"):
            yield entry


def normalize(entry: dict) -> dict | None:
    slug = canonical_slug(str(entry["slug"]))
    if not slug:
        return None
    web = [h for h in (host_of(str(u)) for u in (entry.get("web_targets") or [])) if h]
    api = [h for h in (host_of(str(u)) for u in (entry.get("api_targets") or [])) if h]
    hosts = []
    for h in web + api + ([host_of(str(entry["primary_host"]))] if entry.get("primary_host") else []):
        if h and h not in hosts:
            hosts.append(h)
    ptype = str(entry.get("program_type") or "").lower()
    return {
        "id": slug,
        "slug_suffix": None,  # tidak diketahui dari artefak; biarkan kosong
        "platform": str(entry.get("platform") or "independent").lower(),
        "name": entry.get("program") or entry.get("slug"),
        "program_type": "bug bounty" if "bounty" in ptype else ("vdp" if "vdp" in ptype else None),
        "asset_type": str(entry.get("asset_type") or "").lower() or None,
        "primary_host": (host_of(str(entry["primary_host"])) if entry.get("primary_host")
                         else (hosts[0] if hosts else None)),
        "in_scope_hosts": json.dumps(sorted(hosts)) if hosts else None,
        "scope_items": json.dumps({"web": sorted(set(web)), "api": sorted(set(api))}) if (web or api) else None,
        "login_gate": "unknown",  # artefak tidak menyatakannya; jangan menebak
        "intel_policy_md": str(entry.get("notes") or "")[:100_000] or None,
        "source": SOURCE,
    }


ALLOWED_PLATFORM = {"hackerone", "bugcrowd", "yeswehack", "intigriti", "vdp", "independent", "internal"}
ALLOWED_ASSET = {"web", "api", "mobile", "cidr", "binary"}
COLUMNS = (
    "id", "slug_suffix", "platform", "name", "program_type", "asset_type",
    "primary_host", "in_scope_hosts", "scope_items", "login_gate",
    "intel_policy_md", "source",
)


def migrate(con: sqlite3.Connection, path: Path, *, apply: bool) -> dict:
    rows = [r for r in (normalize(e) for e in iter_entries(path)) if r]
    skipped = [{"slug": str(e.get("slug")), "gate": "invalid", "reason": "platform/asset_type di luar enum"}
               for e in iter_entries(path)
               if normalize(e) and (normalize(e)["platform"] not in ALLOWED_PLATFORM or
                                    normalize(e)["asset_type"] not in ALLOWED_ASSET)]
    valid = [r for r in rows if r["platform"] in ALLOWED_PLATFORM and
             (r["asset_type"] is None or r["asset_type"] in ALLOWED_ASSET)]
    existing = {r[0] for r in con.execute("SELECT id FROM candidate_targets")}
    to_insert = [r for r in valid if r["id"] not in existing]
    to_fill = [r for r in valid if r["id"] in existing]

    run_id = discovery.start_run(con) if apply else "dry-run"
    if apply:
        for r in to_insert:
            cols = ", ".join(COLUMNS)
            marks = ", ".join("?" for _ in COLUMNS)
            con.execute(
                f"INSERT INTO candidate_targets ({cols}, state, probe_state, intel_state, last_run_id)"
                f" VALUES ({marks}, 'new', 'unprobed', 'none', ?)",
                tuple(r[c] for c in COLUMNS) + (run_id,),
            )
        for r in to_fill:
            # Lengkapi hanya kolom yang masih kosong; jangan timpa kerja operator.
            sets, params = [], []
            for c in COLUMNS:
                if c == "id":
                    continue
                if r.get(c):
                    sets.append(f"{c}=COALESCE({c}, ?)")
                    params.append(r[c])
            if sets:
                params.append(r["id"])
                con.execute(f"UPDATE candidate_targets SET {', '.join(sets)} WHERE id=?", params)
        discovery.finish_run(con, run_id, len(to_insert), 1, skipped)
        insert_event(con, agent_id="migrate-joni-artifacts", event_type="discovery.run",
                     run_id=run_id, payload={"source": SOURCE, "path": str(path),
                                             "inserted": len(to_insert), "filled": len(to_fill),
                                             "skipped": skipped})
        con.commit()
    return {"source": SOURCE, "total_entries": len(rows), "inserted": len(to_insert),
            "filled": len(to_fill), "skipped": skipped, "run_id": run_id, "applied": apply}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("targets_json", type=Path)
    ap.add_argument("--apply", action="store_true", help="tulis ke DB (default: dry-run)")
    args = ap.parse_args()
    if not args.targets_json.is_file():
        print(f"file tidak ditemukan: {args.targets_json}", file=sys.stderr)
        return 2
    con = get_conn()
    try:
        result = migrate(con, args.targets_json, apply=args.apply)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
