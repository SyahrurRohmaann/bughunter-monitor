"""Discovery kandidat target (migrasi 006): ingest -> triage -> deep intel.

Tiga job deterministik terpisah (murah ke mahal), dipanggil dari router
`POST /api/targets/discover` (ingest + triage) dan `POST .../import`
(deep intel on-demand single). Kandidat TIDAK PERNAH menulis tabel `targets`
sebelum operator import — state di sini hanya candidate_targets.

Sumber feed (dipindah dari scripts/target-refill.sh joni, logika gate sama):
  1. bountyindex.in        — umur program (firstSeenAt) + maxBounty
  2. arkadiyt/bounty-targets-data — in-scope list utuh {type,target|uri,name}
  3. security-research-library    — VDP scope enumerable (dipakai bila MIN_BOUNTY=0)

Kontrak state:
  state       : new -> candidate -> (ready | rejected | expired) -> imported
  probe_state : unprobed -> probing -> (probed | probe_failed)
  intel_state : none -> fetching -> (fresh | stale)   [stale + TTL 7d]
Ranking tiered (pool HANYA probe_state='probed' atau 'probe_failed'):
  intel fresh > probed > probe_failed; lalu data-completeness, age NULLS LAST,
  payout DESC. Kandidat tanpa data tidak didiskriminasi ke 0 (koreksi review).
"""

from __future__ import annotations

import json
import re
import urllib.parse
import uuid
from datetime import datetime, timedelta, timezone

import httpx

from controlplane.db.conn import now_utc

INTEL_TTL_DAYS = 7
SCHEDULE_TOP_N = int(5)
SAT_MAX_REWARDED = 150.0
MIN_BOUNTY_DEFAULT = 500.0
PROBE_TIMEOUT_S = 25.0
POLICY_TIMEOUT_S = 30.0

SOURCE_BOUNTYINDEX = "bountyindex"
SOURCE_BTD = "bounty-targets-data"
SOURCE_VDP = "security-research-library"

# Feed otomatis hanya bugcrowd (BOUNTYINDEX_URL + BTD_URL). Platform lain
# tetap bisa dibuat manual via POST /api/targets; wizard melaporkan 0 kandidat.
SUPPORTED_PLATFORMS = ("bugcrowd", "independent", "vdp", "internal",
                       "hackerone", "yeswehack", "intigriti")

BOUNTYINDEX_URL = ("https://www.bountyindex.in/api/export/programs"
                   "?format=json&platform=bugcrowd")
BTD_URL = ("https://raw.githubusercontent.com/arkadiyt/bounty-targets-data/main/"
           "data/bugcrowd_data.json")
ENGAGEMENT_URL = "https://bugcrowd.com/engagements/"

STORE_HOSTS = {"apps.apple.com", "play.google.com", "itunes.apple.com"}
BLOCKED_HOSTS = {"marketplace.atlassian.com", "id.atlassian.com", "bugcrowd.com"}

_SUFFIXES = ("-mbb-og", "-bb-og", "-public-mbb-og", "-og1", "-mbb-og2", "-mbb-public",
             "-vdp-pro", "-vdp", "-og", "-mbb", "-bb", "-public", "-market",
             "-marketplace")


class DiscoveryUnavailable(Exception):
    """Semua sumber feed gagal dijangkau — run ditandai error, queue utuh."""


# --- HTTP client factory (tes meng-inject MockTransport di sini) --------------

_http_factory = None


def set_http_factory(factory) -> None:
    """Ganti pabrik httpx.Client (tes: MockTransport). None = default."""
    global _http_factory
    _http_factory = factory


def _client() -> httpx.Client:
    if _http_factory is not None:
        return _http_factory()
    return httpx.Client()


# --- slug canonicalization (dari joni, bug 2026-11-13: suffix duplikat) ------

def canonical_slug(raw: str, url: str = "") -> str:
    for src in (url, raw):
        if not src:
            continue
        seg = urllib.parse.urlparse(src).path.rstrip("/").rsplit("/", 1)[-1]
        if seg and seg not in ("engagements", "programs"):
            return seg
    return (raw or "").strip("/").rsplit("/", 1)[-1]


def slug_key(slug: str) -> str:
    s = slug.lower()
    changed = True
    while changed and s:
        changed = False
        for suf in _SUFFIXES:
            if s.endswith(suf):
                s = s[: -len(suf)]
                changed = True
                break
    return re.sub(r"[^a-z0-9]", "", s)


# --- ingest -------------------------------------------------------------------

def _fetch_json(client: httpx.Client, url: str):
    r = client.get(url, timeout=90.0, follow_redirects=True)
    r.raise_for_status()
    return r.json()


def ingest(con, min_bounty: float = MIN_BOUNTY_DEFAULT) -> tuple[int, list[str]]:
    """Ambil feed, tulis kandidat state='new'. Return (added, sources_ok)."""
    sources_ok: list[str] = []
    bi, btd = [], []
    with _client() as client:
        try:
            bi = _fetch_json(client, BOUNTYINDEX_URL)
            if isinstance(bi, dict):
                bi = bi.get("programs") or bi.get("data") or []
            sources_ok.append(SOURCE_BOUNTYINDEX)
        except Exception:
            bi = []
        try:
            btd = _fetch_json(client, BTD_URL)
            sources_ok.append(SOURCE_BTD)
        except Exception:
            btd = []
    if not sources_ok:
        raise DiscoveryUnavailable("semua sumber discovery unreachable")

    candidates: dict[str, dict] = {}
    for r in bi:
        if not isinstance(r, dict):
            continue
        slug = canonical_slug(r.get("slug") or r.get("handle") or "",
                              r.get("url") or "")
        if not slug:
            continue
        payout = float(r.get("maxBounty") or 0)
        if payout < min_bounty:
            continue
        state = (r.get("submissionState") or "").lower()
        if state and state not in ("open", "none", "null"):
            continue
        age = None
        fs = r.get("firstSeenAt")
        if fs:
            try:
                t = datetime.fromisoformat(str(fs).replace("Z", "+00:00"))
                age = (datetime.now(timezone.utc) - t).days
            except ValueError:
                age = None
        candidates[slug] = {
            "slug_suffix": None, "name": r.get("name") or "",
            "max_payout": payout, "age_days": age,
            "scope_url": r.get("url") or f"https://bugcrowd.com/engagements/{slug}",
            "source": SOURCE_BOUNTYINDEX,
        }

    for r in btd:
        if not isinstance(r, dict):
            continue
        slug = canonical_slug("", r.get("url") or "")
        if not slug:
            continue
        payout = float(r.get("max_payout") or 0)
        if payout < min_bounty:
            continue
        tgt = (r.get("targets") or {}).get("in_scope") or []
        tgt = tgt if isinstance(tgt, list) else []
        scope_hosts, scope_items = [], []
        for it in tgt:
            if isinstance(it, dict):
                v = it.get("uri") or it.get("target") or ""
                nm = it.get("name") or ""
                ty = (it.get("type") or "other").lower()
            else:
                v, nm, ty = str(it), "", "other"
            h = re.sub(r"^[a-z]+://", "", v).split("/")[0].strip().lower()
            h = h.lstrip("*.")
            if h and "." in h and " " not in h:
                scope_hosts.append(h)
            scope_items.append({"host": h, "type": ty, "name": nm, "raw": v})
        prev = candidates.get(slug)
        if prev is not None:
            prev["in_scope_hosts"] = usable_hosts({"in_scope_hosts": scope_hosts})[:40]
            prev["scope_items"] = scope_items
            if payout:
                prev["max_payout"] = payout
        else:
            candidates[slug] = {
                "name": r.get("name") or "",
                "max_payout": payout, "age_days": None,
                "scope_url": r.get("url") or f"{ENGAGEMENT_URL}{slug}",
                "source": SOURCE_BTD,
                "in_scope_hosts": usable_hosts({"in_scope_hosts": scope_hosts})[:40],
                "scope_items": scope_items,
            }

    now = now_utc()
    added = 0
    con.execute("BEGIN IMMEDIATE")
    try:
        taken = {row["id"] for row in
                 con.execute("SELECT id FROM candidate_targets").fetchall()}
        imported = {row["id"] for row in
                    con.execute("SELECT id FROM targets").fetchall()}
        for slug, c in candidates.items():
            if slug_key(slug) in {slug_key(s) for s in taken | imported}:
                continue
            con.execute(
                "INSERT INTO candidate_targets (id, slug_suffix, platform, name,"
                " primary_host, in_scope_hosts, scope_items, max_payout, age_days,"
                " state, source, created_at, updated_at)"
                " VALUES (?, ?, 'bugcrowd', ?, ?, ?, ?, ?, ?, 'new', ?, ?, ?)",
                (slug, c.get("slug_suffix"), c.get("name") or "",
                 (c.get("in_scope_hosts") or [None])[0] if c.get("in_scope_hosts") else None,
                 json.dumps(c["in_scope_hosts"]) if c.get("in_scope_hosts") else None,
                 json.dumps(c["scope_items"]) if c.get("scope_items") else None,
                 c.get("max_payout"), c.get("age_days"), c.get("source"), now, now))
            added += 1
        con.commit()
    except Exception:
        con.rollback()
        raise
    return added, sources_ok


# --- triage: probe murah ------------------------------------------------------

def is_blocked_host(h: str | None) -> bool:
    if not h:
        return False
    return any(h == b or h.endswith("." + b) for b in BLOCKED_HOSTS)


def is_store_host(h: str | None) -> bool:
    return bool(h) and h in STORE_HOSTS


def load_json_list(value) -> list:
    """Kolom JSON TEXT dari SQLite -> list. List asli dikembalikan apa adanya.

    Tanpa ini `in_scope_hosts` (TEXT '["a.com"]') diiterasi karakter-per-karakter.
    Nilai rusak/kosong -> list kosong, bukan exception (probe gagal = tier bawah).
    """
    if value is None or value == "":
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8", "replace")
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return []
    return list(parsed) if isinstance(parsed, (list, tuple)) else []


def usable_hosts(c: dict) -> list[str]:
    hosts = [h for h in load_json_list(c.get("in_scope_hosts")) if h]
    return [h for h in hosts
            if not is_blocked_host(h) and not is_store_host(h)]


def _slug_alive(client: httpx.Client, slug: str) -> bool:
    try:
        r = client.get(f"https://bugcrowd.com/engagements/{slug}",
                       timeout=PROBE_TIMEOUT_S, follow_redirects=True,
                       headers={"User-Agent": "Mozilla/5.0"})
        return r.status_code == 200
    except Exception:
        return False


def _saturation(client: httpx.Client, slug: str) -> tuple[int | None, float | None]:
    """rewarded_vulns + avg_payout dari halaman program; gagal = (None, None)."""
    try:
        r = client.get(f"https://bugcrowd.com/engagements/{slug}",
                       timeout=PROBE_TIMEOUT_S, follow_redirects=True,
                       headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code != 200:
            return None, None
        m = re.search(r'"rewardedVulnerabilities"\s*:\s*(\d+)', r.text)
        rewarded = int(m.group(1)) if m else None
        m2 = re.search(r'"averagePayout"\s*:\s*([\d.]+)', r.text)
        avg = float(m2.group(1)) if m2 else None
        return rewarded, avg
    except Exception:
        return None, None


def triage(con, run_id: str, limit: int = 12) -> dict:
    """Probe kandidat state='candidate'/'new' (pool teratas per ranking).

    Return ringkasan {probed, failed, saturated, dead}. Slug mati/kejenuhan =
    state 'rejected' (reason di discovery_runs.skipped). Login gate: verdict
    UPSERT (cold-start aman tanpa file cache — koreksi review).
    """
    rows = con.execute(
        "SELECT * FROM candidate_targets WHERE state IN ('new','candidate')"
        " ORDER BY updated_at ASC LIMIT ?", (limit,)).fetchall()
    skipped: list[dict] = []
    counts = {"probed": 0, "failed": 0, "saturated": 0, "dead": 0, "opaque": 0}
    now = now_utc()
    with _client() as client:
        for row in rows:
            c = dict(row)
            slug = c["id"]
            con.execute("UPDATE candidate_targets SET probe_state='probing',"
                        " updated_at=? WHERE id=?", (now, slug))
            hosts = usable_hosts(c)
            if c.get("in_scope_hosts") and not hosts:
                skipped.append({"slug": slug, "gate": "blocked_host",
                                "reason": "semua host in-scope terblokir/store"})
                counts["opaque"] += 1
                _reject(con, slug, run_id, now)
                continue
            alive = _slug_alive(client, slug)
            if not alive:
                skipped.append({"slug": slug, "gate": "dead_slug",
                                "reason": "engagements/<slug> tidak 200"})
                counts["dead"] += 1
                _reject(con, slug, run_id, now)
                continue
            rewarded, avg = _saturation(client, slug)
            if rewarded is not None and rewarded > SAT_MAX_REWARDED:
                skipped.append({"slug": slug, "gate": "saturated",
                                "reason": f"rewarded={rewarded} > {SAT_MAX_REWARDED:g}"})
                counts["saturated"] += 1
                _reject(con, slug, run_id, now)
                continue
            new_state = "candidate" if c["state"] == "new" else c["state"]
            if rewarded is None and avg is None:
                counts["failed"] += 1
                probe_state = "probe_failed"
            else:
                counts["probed"] += 1
                probe_state = "probed"
            con.execute(
                "UPDATE candidate_targets SET probe_state=?, state=?,"
                " rewarded_vulns=COALESCE(?, rewarded_vulns),"
                " avg_payout=COALESCE(?, avg_payout),"
                " primary_host=COALESCE(?, primary_host),"
                " last_run_id=?, updated_at=? WHERE id=?",
                (probe_state, new_state, rewarded, avg,
                 hosts[0] if hosts else None, run_id, now, slug))
    return {"counts": counts, "skipped": skipped}


def _reject(con, slug: str, run_id: str, now: str) -> None:
    con.execute("UPDATE candidate_targets SET state='rejected', last_run_id=?,"
                " updated_at=? WHERE id=?", (run_id, now, slug))


# --- deep intel: policy page, top-N + TTL ------------------------------------

def intel_stale(c: dict, now: datetime | None = None) -> bool:
    exp = c.get("intel_expires_at")
    if not c.get("intel_policy_md"):
        return True
    if not exp:
        return True
    now = now or datetime.now(timezone.utc)
    try:
        t = datetime.fromisoformat(str(exp).replace("Z", "+00:00"))
        return t <= now
    except ValueError:
        return True


def fetch_intel(con, slug: str) -> str:
    """Fetch policy page sekali, simpan intel_policy_md + TTL 7 hari."""
    now_dt = datetime.now(timezone.utc)
    now = now_utc()
    con.execute("UPDATE candidate_targets SET intel_state='fetching',"
                " updated_at=? WHERE id=?", (now, slug))
    try:
        with _client() as client:
            r = client.get(f"https://bugcrowd.com/engagements/{slug}",
                           timeout=POLICY_TIMEOUT_S, follow_redirects=True,
                           headers={"User-Agent": "Mozilla/5.0"})
            r.raise_for_status()
            md = r.text
        expires = (now_dt + timedelta(days=INTEL_TTL_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
        con.execute(
            "UPDATE candidate_targets SET intel_policy_md=?, intel_fetched_at=?,"
            " intel_expires_at=?, intel_state='fresh', state='ready', updated_at=?"
            " WHERE id=?", (md[:200000], now, expires, now, slug))
        con.commit()
        return "fresh"
    except Exception as exc:
        con.execute("UPDATE candidate_targets SET intel_state='stale',"
                    " updated_at=? WHERE id=?", (now, slug))
        con.commit()
        raise RuntimeError(f"intel fetch gagal untuk {slug}: {exc}") from exc


def schedule_top_intel(con, top_n: int = SCHEDULE_TOP_N) -> list[str]:
    """Fetch intel untuk top-N kandidat eligible (murah dulu, tidak massal)."""
    ranked = rank_pool(con)[:top_n]
    done = []
    for c in ranked:
        if not intel_stale(c):
            continue
        try:
            fetch_intel(con, c["id"])
            done.append(c["id"])
        except RuntimeError:
            continue
    return done


# --- ranking tiered (koreksi review: bukan nilai netral 0) -------------------

def _completeness(c: dict) -> int:
    score = 0
    if c.get("max_payout") is not None and c["max_payout"] > 0:
        score += 1
    if c.get("age_days") is not None:
        score += 1
    if c.get("in_scope_hosts"):
        score += 1
    return score


def rank_pool(con) -> list[dict]:
    """Kandidat eligible urut tier: intel fresh > probed > probe_failed.

    HANYA probe_state IN (probed, probe_failed) yang masuk pool (unprobed
    DILARANG — koreksi review #1). Data kosong = tier lebih rendah, bukan 0.
    """
    rows = con.execute(
        "SELECT * FROM candidate_targets WHERE state IN ('candidate','ready')"
        " AND probe_state IN ('probed','probe_failed')").fetchall()
    out = []
    for r in rows:
        c = dict(r)
        intel_tier = 0 if c.get("intel_state") == "fresh" else 1
        probe_tier = 0 if c["probe_state"] == "probed" else 1
        out.append((intel_tier, probe_tier, -_completeness(c),
                    1 if c.get("age_days") is None else 0,
                    c.get("age_days") or 0,
                    -(c.get("max_payout") or 0), c["id"]))
    out.sort()
    by_id = {r["id"]: dict(r) for r in rows}
    return [by_id[t[-1]] for t in out]


# --- import operator ----------------------------------------------------------

def import_candidate(con, slug: str, actor: str) -> dict:
    """Import kandidat READY ke tabel targets (satu-satunya jalur).

    Intel stale → fetch ulang on-demand (single request, bukan massal).
    Transisi state lewat machine targets (aturan keras #3).
    """
    row = con.execute("SELECT * FROM candidate_targets WHERE id=?", (slug,)).fetchone()
    if row is None:
        raise LookupError(f"kandidat tidak ada: {slug}")
    c = dict(row)
    if c["state"] == "imported":
        raise ValueError(f"kandidat sudah diimport: {slug}")
    if c["state"] == "rejected":
        raise ValueError(f"kandidat ditolak, tidak bisa diimport: {slug}")
    if intel_stale(c):
        fetch_intel(con, slug)
        c = dict(con.execute("SELECT * FROM candidate_targets WHERE id=?",
                             (slug,)).fetchone())
    hosts = usable_hosts(c) or list(c.get("in_scope_hosts") or [])
    if not hosts:
        raise ValueError(f"kandidat tanpa host yang bisa diuji: {slug}")
    primary = c.get("primary_host") or hosts[0]
    now = now_utc()
    from controlplane.db import transitions as tr
    con.execute(
        "INSERT INTO targets (id, program_name, platform, asset_type,"
        " primary_host, in_scope_hosts, login_required, login_gate_note)"
        " VALUES (?, ?, 'bugcrowd', ?, ?, ?, ?, ?)",
        (slug, c.get("name") or slug, c.get("asset_type") or "web", primary,
         json.dumps(hosts[:40]),
         1 if c.get("login_gate") == "accept_manual" else 0,
         c.get("login_gate")))
    tr.transition_target(con, row_id=slug, from_status=None, to_status="queued",
                         actor=actor, trigger="import_candidate")
    con.execute("UPDATE candidate_targets SET state='imported', updated_at=?"
                " WHERE id=?", (now, slug))
    con.commit()
    return {"target_id": slug, "primary_host": primary, "hosts": len(hosts)}


def start_run(con, *, provider_id: str | None = None, model_id: str | None = None,
              platform: str | None = None) -> str:
    run_id = str(uuid.uuid4())
    con.execute(
        "INSERT INTO discovery_runs (id, started_at, provider_id, model_id, platform)"
        " VALUES (?, ?, ?, ?, ?)",
        (run_id, now_utc(), provider_id, model_id, platform))
    con.commit()
    return run_id


def finish_run(con, run_id: str, added: int, sources_ok: int, skipped: list[dict],
               error: str | None = None) -> None:
    con.execute(
        "UPDATE discovery_runs SET finished_at=?, sources_ok=?, added=?,"
        " skipped=?, error=? WHERE id=?",
        (now_utc(), sources_ok, added, json.dumps(skipped) if skipped else None,
         error, run_id))
    con.commit()
