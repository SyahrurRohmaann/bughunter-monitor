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

import html as html_lib
import json
import re
import urllib.parse
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import httpx
import yaml

from controlplane.db.conn import now_utc

INTEL_TTL_DAYS = 7
SCHEDULE_TOP_N = int(5)
SAT_MAX_REWARDED = 150.0
MIN_BOUNTY_DEFAULT = 500.0
PROBE_TIMEOUT_S = 25.0
POLICY_TIMEOUT_S = 30.0
POLICY_TEXT_MAX = 8000
# Probe triage paralel (N41): 12 probe serial x 25s = 300s worst case ->
# nginx 504 di produksi. 6 worker => worst case ~2 gelombang x 25s = 50s.
PROBE_PARALLEL_WORKERS = 6

SOURCE_BOUNTYINDEX = "bountyindex"
SOURCE_BTD = "bounty-targets-data"
SOURCE_VDP = "security-research-library"
SOURCE_BTD_PER_PLATFORM = "bounty-targets-data-{platform}"
SOURCE_PD = "public-bugbounty-programs"

# Platform yang punya feed publik otomatis (sumber data bounty-targets-data):
# bugcrowd diambil dari bountyindex + bounty-targets-data, sisanya dari file
# per-platform di repo yang sama. `independent` dari feed agregat
# projectdiscovery/public-bugbounty-programs (program direct/VDP di luar 4
# platform besar). Semua feed adalah sumber publik di internet.
SUPPORTED_PLATFORMS = ("bugcrowd", "independent", "vdp", "internal",
                       "hackerone", "yeswehack", "intigriti")
# Platform dengan sumber feed otomatis (used by wizard/UI untuk validasi).
FEED_PLATFORMS = ("bugcrowd", "hackerone", "yeswehack", "intigriti",
                  "independent")

BOUNTYINDEX_URL = ("https://www.bountyindex.in/api/export/programs"
                   "?format=json&platform=bugcrowd")
_BTD_BASE = ("https://raw.githubusercontent.com/arkadiyt/bounty-targets-data/"
             "main/data/")
BTD_URL = f"{_BTD_BASE}bugcrowd_data.json"
BTD_PLATFORM_URLS = {
    "hackerone": f"{_BTD_BASE}hackerone_data.json",
    "intigriti": f"{_BTD_BASE}intigriti_data.json",
    "yeswehack": f"{_BTD_BASE}yeswehack_data.json",
}
# Feed independent: YAML agregat program direct (di luar platform berbayar).
# Entry di sini yang URL-nya TIDAK di platform besar (hackerone/bugcrowd/
# yeswehack/intigriti) dianggap program independent; sisanya duplikat feed
# per-platform dan dibuang agar tidak dobel dengan FEED_PLATFORMS lain.
PD_DATA_URL = ("https://raw.githubusercontent.com/projectdiscovery/"
               "public-bugbounty-programs/main/src/data.yaml")
_PD_HOSTED_ON = ("hackerone.com", "bugcrowd.com", "yeswehack.com",
                 "intigriti.com")
ENGAGEMENT_URL = "https://bugcrowd.com/engagements/"

# Halaman program untuk cek liveness per platform (triage). Bugcrowd diprobe
# di halaman engagement (mengandung stats saturasi); platform lain cukup cek
# halaman program 200 OK.
LIVENESS_URL = {
    "bugcrowd": "https://bugcrowd.com/engagements/",
    "hackerone": "https://hackerone.com/",
    "intigriti": "https://app.intigriti.com/programs/",
    "yeswehack": "https://yeswehack.com/programs/",
}
# Kunci host di scope JSON per platform (bentuk item berbeda-beda).
SCOPE_KEYS = {
    "bugcrowd": ("uri", "target"),
    "hackerone": ("asset_identifier",),
    "intigriti": ("endpoint",),
    "yeswehack": ("target",),
}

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


_agent_transport_factory = None


def set_agent_transport_factory(factory) -> None:
    """Ganti transport AgentClient untuk jalur LLM (tes: MockTransport).

    None = transport default (jaringan nyata). Factory mengembalikan
    httpx.MockTransport (bukan Client). Terpisah dari
    :func:`set_http_factory` supaya mock feed dan mock LLM tidak saling
    menimpa di tes.
    """
    global _agent_transport_factory
    _agent_transport_factory = factory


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

def _parse_pd_yaml(payload: str) -> dict[str, dict]:
    """Feed projectdiscovery data.yaml -> kandidat platform `independent`.

    Hanya entry yang URL-nya TIDAK di salah satu platform besar
    (_PD_HOSTED_ON) — sisanya duplikat feed per-platform yang sudah
    diingest terpisah. Tanpa domains = tanpa scope host yang bisa diuji,
    dibuang. max_payout tidak tersedia di feed ini (None).
    """
    try:
        doc = yaml.safe_load(payload) or {}
    except yaml.YAMLError:
        return {}
    out: dict[str, dict] = {}
    for p in doc.get("programs") or []:
        if not isinstance(p, dict):
            continue
        url = str(p.get("url") or "").strip()
        host_url = urllib.parse.urlparse(url).hostname or ""
        if not host_url or any(host_url == d or host_url.endswith("." + d)
                               for d in _PD_HOSTED_ON):
            continue
        domains = [str(d).strip().lower() for d in (p.get("domains") or [])
                   if str(d).strip()]
        if not domains:
            continue
        name = str(p.get("name") or "").strip()
        slug = slug_key(name) or slug_key(host_url)
        if not slug:
            continue
        out[slug] = {
            "name": name or slug,
            "max_payout": None,
            "age_days": None,
            "scope_url": url,
            "source": SOURCE_PD,
            "in_scope_hosts": usable_hosts({"in_scope_hosts": domains})[:40],
            "scope_items": [{"host": h, "type": "web", "name": name, "raw": h}
                            for h in domains],
        }
    return out


def _fetch_json(client: httpx.Client, url: str):
    r = client.get(url, timeout=90.0, follow_redirects=True)
    r.raise_for_status()
    return r.json()


def _scope_hosts_from_items(items, platform: str) -> tuple[list[str], list[dict]]:
    """Normalisasi item in_scope platform-specific -> (hosts, scope_items).

    Bentuk item berbeda per platform (bugcrowd: uri/target, hackerone:
    asset_identifier + asset_type, intigriti: endpoint, yeswehack: target).
    Hanya nilai berbentuk host (ada titik, tanpa spasi, bukan placeholder
    `<...>`) yang masuk daftar host.
    """
    keys = SCOPE_KEYS.get(platform, ("uri", "target", "asset_identifier", "endpoint"))
    hosts: list[str] = []
    scope_items: list[dict] = []
    for it in items or []:
        if isinstance(it, dict):
            v = ""
            for k in keys:
                if it.get(k):
                    v = str(it[k])
                    break
            if not v:
                v = str(it.get("uri") or it.get("target") or "")
            nm = it.get("name") or it.get("description") or ""
            ty = (it.get("type") or it.get("asset_type") or "other")
            ty = str(ty).lower()
        else:
            v, nm, ty = str(it), "", "other"
        h = re.sub(r"^[a-z]+://", "", v).split("/")[0].strip().lower()
        wildcard = h.startswith("*.")
        h = h.lstrip("*.")
        if h.startswith("<") or ">" in h:
            h = ""
        if h and " " not in h and "." in h:
            # Pola wildcard dari feed (`*.example.com`) harus masuk scope apa
            # adanya; tanpa ini subdomain sah (www.example.com) ditolak
            # validator dan worker berhenti (exit 20 -> blocked).
            hosts.append(f"*.{h}" if wildcard else h)
        scope_items.append({"host": h, "type": ty, "name": nm, "raw": v})
    return hosts, scope_items


def _parse_btd(payload, platform: str) -> dict[str, dict]:
    """Feed bounty-targets-data (bugcrowd/hackerone/intigriti/yeswehack) -> kandidat."""
    out: dict[str, dict] = {}
    for r in payload or []:
        if not isinstance(r, dict):
            continue
        slug = canonical_slug("", r.get("url") or "")
        if not slug or slug in ("detail", "programs"):
            slug = str(r.get("handle") or r.get("id") or "").strip()
        if not slug:
            continue
        payout = float(r.get("max_payout") or 0)
        status = str(r.get("status") or r.get("submission_state") or "").lower()
        if status and status not in ("open", "none", "null", "public"):
            continue
        if r.get("public") is False or r.get("disabled") is True:
            continue
        tgt = r.get("targets")
        if isinstance(tgt, dict):
            tgt = tgt.get("in_scope")
        hosts, scope_items = _scope_hosts_from_items(tgt if isinstance(tgt, list) else [],
                                                     platform)
        out[slug] = {
            "name": r.get("name") or "",
            "max_payout": payout, "age_days": None,
            "scope_url": r.get("url") or (f"https://hackerone.com/{slug}"
                                          if platform == "hackerone" else ""),
            "source": SOURCE_BTD_PER_PLATFORM.format(platform=platform),
            "in_scope_hosts": usable_hosts({"in_scope_hosts": hosts})[:40],
            "scope_items": scope_items,
        }
    return out


def ingest(con, min_bounty: float = MIN_BOUNTY_DEFAULT,
           platform: str = "bugcrowd") -> tuple[int, list[str]]:
    """Ambil feed publik internet untuk `platform`, tulis kandidat state='new'.

    Return (added, sources_ok). Bugcrowd: bountyindex + bounty-targets-data.
    Platform lain: file bounty-targets-data per-platform (hackerone/intigriti/
    yeswehack). Platform tanpa feed otomatis -> DiscoveryUnavailable.
    """
    if platform not in FEED_PLATFORMS:
        raise DiscoveryUnavailable(
            f"platform {platform} belum punya feed otomatis "
            f"(didukung: {', '.join(FEED_PLATFORMS)}); pakai tambah manual")
    sources_ok: list[str] = []
    candidates: dict[str, dict] = {}

    with _client() as client:
        if platform == "bugcrowd":
            bi, btd = [], []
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
            parsed = _parse_btd(btd, "bugcrowd")
            for slug, c in parsed.items():
                if c.get("max_payout") and c["max_payout"] < min_bounty:
                    continue
                prev = candidates.get(slug)
                if prev is not None:
                    prev["in_scope_hosts"] = c["in_scope_hosts"]
                    prev["scope_items"] = c["scope_items"]
                    if c.get("max_payout"):
                        prev["max_payout"] = c["max_payout"]
                    if not prev.get("name"):
                        prev["name"] = c["name"]
                else:
                    c["source"] = SOURCE_BTD
                    candidates[slug] = c
        else:
            if platform == "independent":
                try:
                    r = client.get(PD_DATA_URL, timeout=90.0,
                                   follow_redirects=True)
                    r.raise_for_status()
                    parsed = _parse_pd_yaml(r.text)
                    sources_ok.append(SOURCE_PD)
                except Exception:
                    parsed = {}
                if not sources_ok:
                    raise DiscoveryUnavailable(
                        "sumber discovery independent unreachable")
                for slug, c in parsed.items():
                    candidates[slug] = c
            else:
                url = BTD_PLATFORM_URLS[platform]
                try:
                    payload = _fetch_json(client, url)
                    sources_ok.append(
                        SOURCE_BTD_PER_PLATFORM.format(platform=platform))
                except Exception:
                    payload = []
                if not sources_ok:
                    raise DiscoveryUnavailable(
                        f"sumber discovery {platform} unreachable")
                for slug, c in _parse_btd(payload, platform).items():
                    if c.get("max_payout") and c["max_payout"] < min_bounty:
                        continue
                    candidates[slug] = c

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
                " state, source, scope_url, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', ?, ?, ?, ?)",
                (slug, c.get("slug_suffix"), platform, c.get("name") or "",
                 (c.get("in_scope_hosts") or [None])[0] if c.get("in_scope_hosts") else None,
                 json.dumps(c["in_scope_hosts"]) if c.get("in_scope_hosts") else None,
                 json.dumps(c["scope_items"]) if c.get("scope_items") else None,
                 c.get("max_payout"), c.get("age_days"), c.get("source"),
                 c.get("scope_url"), now, now))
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


def _slug_alive(client: httpx.Client, slug: str, platform: str = "bugcrowd",
                scope_url: str | None = None) -> bool:
    """Cek URL program yang berasal dari feed masih hidup."""
    if platform == "independent" and scope_url:
        url = scope_url
    else:
        base = LIVENESS_URL.get(platform, ENGAGEMENT_URL)
        url = f"{base}{slug}" if platform == "bugcrowd" else base
    try:
        r = client.get(url, timeout=PROBE_TIMEOUT_S, follow_redirects=True,
                       headers={"User-Agent": "Mozilla/5.0"})
        return r.status_code == 200
    except Exception:
        return False


def _saturation(client: httpx.Client, slug: str) -> tuple[int | None, float | None]:
    """rewarded_vulns + avg_payout dari endpoint statistik JSON Bugcrowd.

    Halaman engagement versi baru tidak lagi menyertakan kedua field di HTML;
    endpoint `/engagements/<slug>/statistics` mengembalikan JSON kecil.
    averagePayout berupa string berformat ("$9,391.17", "$2,000") -> parse
    angka. Gagal apa pun = (None, None) => probe_failed (tetap eligible).
    """
    try:
        r = client.get(f"https://bugcrowd.com/engagements/{slug}/statistics",
                       timeout=PROBE_TIMEOUT_S, follow_redirects=True,
                       headers={"User-Agent": "Mozilla/5.0",
                                "Accept": "application/json"})
        if r.status_code != 200:
            return None, None
        data = r.json()
    except Exception:
        return None, None
    rewarded = data.get("rewardedVulnerabilities")
    try:
        rewarded = int(rewarded) if rewarded is not None else None
    except (TypeError, ValueError):
        rewarded = None
    raw_avg = data.get("averagePayout")
    avg = None
    if raw_avg is not None:
        if isinstance(raw_avg, (int, float)):
            avg = float(raw_avg)
        else:
            digits = re.sub(r"[^0-9.]", "", str(raw_avg))
            try:
                avg = float(digits) if digits else None
            except ValueError:
                avg = None
    return rewarded, avg


def _probe_one(client: httpx.Client, c: dict) -> dict:
    """Probe network satu kandidat: liveness (+ saturasi utk bugcrowd).

    Murni I/O tanpa akses DB — aman dipanggil paralel dari thread pool
    (httpx.Client thread-safe). Return hasil netral DB utk apply_results.
    """
    slug = c["id"]
    platform = c.get("platform") or "bugcrowd"
    alive = _slug_alive(client, slug, platform, c.get("scope_url"))
    if not alive:
        return {"slug": slug, "verdict": "dead"}
    if platform == "bugcrowd":
        rewarded, avg = _saturation(client, slug)
    else:
        rewarded, avg = None, None
    if rewarded is not None and rewarded > SAT_MAX_REWARDED:
        return {"slug": slug, "verdict": "saturated", "rewarded": rewarded}
    if rewarded is None and avg is None:
        return {"slug": slug, "verdict": "failed"}
    return {"slug": slug, "verdict": "probed", "rewarded": rewarded, "avg": avg}


def triage(con, run_id: str, limit: int = 12) -> dict:
    """Probe kandidat state='candidate'/'new' (pool teratas per ranking).

    Return ringkasan {probed, failed, saturated, dead}. Slug mati/kejenuhan =
    state 'rejected' (reason di discovery_runs.skipped). Login gate: verdict
    UPSERT (cold-start aman tanpa file cache — koreksi review).

    Kandidat yang tersangkut 'probing' (proses berhenti di tengah probe:
    API mati / run dibatalkan) dikembalikan ke 'unprobed' lebih dulu supaya
    antrean tidak macet permanen.

    N41: probe network dijalankan PARALEL (ThreadPoolExecutor, 6 worker)
    supaya 12 kandidat x 25s timeout tidak lagi 300s serial; penulisan DB
    tetap serial di thread utama (koneksi SQLite tidak dibagi antar thread).
    """
    con.execute(
        "UPDATE candidate_targets SET probe_state='unprobed', updated_at=?"
        " WHERE probe_state='probing' AND state IN ('new','candidate')",
        (now_utc(),))
    con.commit()
    rows = con.execute(
        "SELECT * FROM candidate_targets WHERE state IN ('new','candidate')"
        " ORDER BY updated_at ASC LIMIT ?", (limit,)).fetchall()
    skipped: list[dict] = []
    counts = {"probed": 0, "failed": 0, "saturated": 0, "dead": 0, "opaque": 0}
    now = now_utc()
    probe_rows: list[dict] = []
    for row in rows:
        c = dict(row)
        con.execute("UPDATE candidate_targets SET probe_state='probing',"
                    " updated_at=? WHERE id=?", (now, c["id"]))
        if c.get("in_scope_hosts") and not usable_hosts(c):
            skipped.append({"slug": c["id"], "gate": "blocked_host",
                            "reason": "semua host in-scope terblokir/store"})
            counts["opaque"] += 1
            _reject(con, c["id"], run_id, now)
            continue
        probe_rows.append(c)
    with _client() as client:
        with ThreadPoolExecutor(max_workers=PROBE_PARALLEL_WORKERS) as pool:
            futures = [pool.submit(_probe_one, client, c) for c in probe_rows]
            results = [f.result() for f in futures]
    by_slug = {r["slug"]: r for r in results}
    for c in probe_rows:
        slug = c["id"]
        r = by_slug[slug]
        if r["verdict"] == "dead":
            skipped.append({"slug": slug, "gate": "dead_slug",
                            "reason": f"program {c.get('platform') or 'bugcrowd'} tidak 200"})
            counts["dead"] += 1
            _reject(con, slug, run_id, now)
            continue
        if r["verdict"] == "saturated":
            skipped.append({"slug": slug, "gate": "saturated",
                            "reason": f"rewarded={r['rewarded']} > {SAT_MAX_REWARDED:g}"})
            counts["saturated"] += 1
            _reject(con, slug, run_id, now)
            continue
        rewarded = r.get("rewarded")
        avg = r.get("avg")
        new_state = "candidate" if c["state"] == "new" else c["state"]
        if r["verdict"] == "failed":
            counts["failed"] += 1
            probe_state = "probe_failed"
        else:
            counts["probed"] += 1
            probe_state = "probed"
        hosts = usable_hosts(c)
        con.execute(
            "UPDATE candidate_targets SET probe_state=?, state=?,"
            " rewarded_vulns=COALESCE(?, rewarded_vulns),"
            " avg_payout=COALESCE(?, avg_payout),"
            " primary_host=COALESCE(?, primary_host),"
            " last_run_id=?, updated_at=? WHERE id=?",
            (probe_state, new_state, rewarded, avg,
             hosts[0] if hosts else None, run_id, now, slug))
    # COMMIT wajib: UPDATE di atas membuka transaksi implisit sqlite3;
    # tanpa ini BEGIN IMMEDIATE di _ingest_llm_candidates gagal
    # "cannot start a transaction within a transaction" (insiden 500
    # produksi 2026-12-02 19:13).
    con.commit()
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


def html_to_text(html: str) -> str:
    """HTML halaman program -> teks kebijakan bersih untuk blok intel prompt.

    Halaman Bugcrowd adalah dokumen HTML besar (~110 KB) yang, bila disimpan
    mentah, membanjiri prompt model ("Peraturan program" berisi <!DOCTYPE html>)
    sekaligus memicu run memanjang. Buang script/style/komentar, ambil teks,
    normalisasi spasi, lalu batasi ukuran.
    """
    if not html:
        return ""
    s = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", html)
    s = re.sub(r"(?s)<!--.*?-->", " ", s)
    s = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h[1-6]|tr|section|article)>", "\n", s)
    s = re.sub(r"(?is)<[^>]+>", " ", s)
    s = html_lib.unescape(s)
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    s = re.sub(r"\n\s*\n+", "\n\n", s)
    s = "\n".join(ln.strip() for ln in s.splitlines()).strip()
    # Buang pengulangan menu/nav panjang yang tak informatif.
    return s[:POLICY_TEXT_MAX]


def intel_url_for(c: dict, slug: str) -> str:
    """URL policy termasuk kandidat llm-triage tanpa scope_url feed.

    Kandidat LLM: host utamanya bukan Bugcrowd — fallback engagement URL
    Bugcrowd pasti 404. Pakai policy_url (dari reason LLM) lalu primary_host
    (halaman program resmi) agar import masih bisa fetch policy darinya.
    """
    if c.get("scope_url"):
        return str(c["scope_url"])
    if c.get("source") == "llm-triage":
        if c.get("policy_url"):
            return str(c["policy_url"])
        return f"https://{str(c.get('primary_host') or slug)}"
    return f"https://bugcrowd.com/engagements/{slug}"


def fetch_intel(con, slug: str) -> str:
    """Fetch policy page sekali, simpan intel_policy_md + TTL 7 hari."""
    now_dt = datetime.now(timezone.utc)
    now = now_utc()
    con.execute("UPDATE candidate_targets SET intel_state='fetching',"
                " updated_at=? WHERE id=?", (now, slug))
    try:
        row = con.execute(
            "SELECT scope_url, source, primary_host, policy_url"
            " FROM candidate_targets WHERE id=?",
            (slug,)).fetchone()
        if row is None:
            raise LookupError(f"kandidat tidak ada: {slug}")
        c = dict(zip(("scope_url", "source", "primary_host", "policy_url"), row))
        url = intel_url_for(c, slug)
        with _client() as client:
            r = client.get(url, timeout=POLICY_TIMEOUT_S,
                           follow_redirects=True,
                           headers={"User-Agent": "Mozilla/5.0"})
            r.raise_for_status()
            md = html_to_text(r.text)
        if not md.strip():
            raise RuntimeError(f"policy kosong dari {url}")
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


# --- LLM triage (N17, TN17.3): usulan kandidat via role_settings.triage ------

def llm_suggest_candidates(con, run_id: str, platform: str, category: str | None,
                           provider_id: str, model_id: str, limit: int = 5,
                           transport: httpx.BaseTransport | None = None) -> dict:
    """Usulkan kandidat target via LLM (role `triage`), lalu filter ketat.

    Alur: render prompt (universal + blok kategori dari DB) -> satu panggilan
    AgentClient -> parse blok ```json -> validasi item -> filter scope
    (blocked/store host + validator glob) -> INSERT candidate_targets dengan
    source='llm-triage' di satu transaksi BEGIN IMMEDIATE.

    Kandidat LLM TIDAK PERNAH menyentuh tabel `targets` (jalur import tetap
    satu-satunya). Host luar scope dibuang + event `scope.violation`.

    Return: {"added": n, "rejected_scope": m, "invalid": k, "skipped": None}
    atau {"skipped": "role_triage_not_set"} bila provider/model kosong
    (parameter maupun role_settings) — jalur feed saja, tanpa error.
    """
    # provider/model: parameter wizard menimpa role_settings; keduanya kosong
    # -> baca role `triage`. Masih kosong -> skip tanpa error (TN17.3).
    pid, mid = provider_id or None, model_id or None
    if not pid or not mid:
        row = con.execute(
            "SELECT provider_id, model_id FROM role_settings WHERE role = 'triage'"
        ).fetchone()
        if row is not None:
            pid = pid or row["provider_id"]
            mid = mid or row["model_id"]
    if not pid or not mid:
        return {"added": 0, "rejected_scope": 0, "invalid": 0,
                "skipped": "role_triage_not_set"}

    prov = con.execute(
        "SELECT base_url, api_key_ref, api_mode FROM model_providers WHERE id = ?",
        (pid,)).fetchone()
    if prov is None:
        return {"added": 0, "rejected_scope": 0, "invalid": 0,
                "skipped": "provider_not_found"}

    from controlplane.orchestrator import discovery_prompts as dp
    prompt = dp.render_discovery_prompt(con, platform, category, jumlah=limit)
    if prompt is None:
        return {"added": 0, "rejected_scope": 0, "invalid": 0,
                "skipped": "no_universal_template"}

    from controlplane.agent.client import AgentClient, ProviderError
    # Key dibaca dari file api_key_ref di dalam chat(); tidak pernah di-log.
    client = AgentClient(base_url=prov["base_url"], model_id=mid,
                         api_key_ref=prov["api_key_ref"],
                         api_mode=prov["api_mode"] or "chat_completions",
                         transport=(_agent_transport_factory() if _agent_transport_factory
                                    is not None else transport))  # MockTransport langsung, bukan Client
    try:
        result = client.chat([{"role": "user", "content": prompt}])
    except Exception as exc:
        # Pesan ProviderError dijamin tanpa key/header (lihat agent/client.py).
        # Kelas lain: hanya nama kelas — pesan bisa memantulkan rahasia.
        reason = exc.__class__.__name__
        status = getattr(exc, "status", None)
        if status is not None:
            reason = f"{reason}:{status}"
        elif isinstance(exc, ProviderError) and str(exc):
            reason = f"{reason}:{str(exc)[:80]}"
        return {"added": 0, "rejected_scope": 0, "invalid": 0,
                "skipped": f"provider_error:{reason}"}

    items, invalid = _parse_llm_candidates(result.content, limit)
    return _ingest_llm_candidates(con, run_id, platform, items, invalid, limit)


def _parse_llm_candidates(content: str | None, limit: int = 5) -> tuple[list[dict], int]:
    """Ekstrak blok ```json dari content; validasi bentuk item.

    Return (items_valid_bentuk, jumlah_invalid). Item wajib dict dengan
    slug + primary_host + in_scope_hosts (list) — selebihnya dilewati
    dengan catatan, bukan error.
    """
    if not content:
        return [], 0
    m = re.search(r"```json\s*(\[.*?\])\s*```", content, re.DOTALL)
    if not m:
        m = re.search(r"(\[\s*\{.*?\}\s*\])", content, re.DOTALL)
    if not m:
        return [], 0
    try:
        raw = json.loads(m.group(1))
    except ValueError:
        return [], 1
    if not isinstance(raw, list):
        return [], 1
    items: list[dict] = []
    invalid = 0
    for it in raw[:limit]:
        if not isinstance(it, dict):
            invalid += 1
            continue
        slug = str(it.get("slug") or "").strip()
        host = str(it.get("primary_host") or "").strip()
        hosts = it.get("in_scope_hosts")
        if not slug or not host or not isinstance(hosts, list) or not hosts:
            invalid += 1
            continue
        clean_hosts = [str(h).strip() for h in hosts if str(h).strip()]
        if not clean_hosts:
            invalid += 1
            continue
        reason = str(it.get("reason") or "")
        items.append({"slug": slug, "name": str(it.get("name") or slug),
                      "primary_host": host, "in_scope_hosts": clean_hosts,
                      "reason": reason,
                      "policy_url": _policy_url_from_reason(reason, host)})
    return items, invalid


def _policy_url_from_reason(reason: str, primary_host: str) -> str:
    """URL policy dari field reason LLM ('peraturan: <URL> | ...').

    Kandidat LLM tanpa scope_url feed; import mem-fallback ke halaman
    Bugcrowd (404 untuk kandidat non-Bugcrowd -> 502 intel_fetch_failed).
    URL di reason adalah sumber policy yang prompt WAJIBkan.
    """
    m = re.search(r"peraturan:\s*(https?://[^\s|]+)", reason, re.IGNORECASE)
    if not m:
        return ""
    url = m.group(1).rstrip(".,);")
    host = urllib.parse.urlparse(url).hostname or ""
    return url if host else ""


def _ingest_llm_candidates(con, run_id: str, platform: str, items: list[dict],
                           invalid: int, limit: int) -> dict:
    """Filter scope + dedup + INSERT candidate_targets (satu transaksi).

    Scope gate per host (aturan keras #5, gagal-tertutup):
    1. Host harus valid secara DNS/URL (:func:`normalize_host`; menyamar ->
       dibuang + event).
    2. Host tidak boleh blocked/store.
    3. Host harus lolos validator glob :func:`host_in_scope` terhadap pola
       kandidat — pola wildcard ``*.x`` melengkapi dirinya dengan apex ``x``
       (LLM sering mengusulkan apex sebagai primary_host + wildcard sebagai
       pola; apex dianggap in-scope kandidatnya, subdomain asing tetap
       dibuang).
    """
    from controlplane.scope.validator import (
        ScopeError,
        host_in_scope,
        normalize_host,
        target_hosts,
    )

    added = 0
    rejected_scope = 0
    if con.in_transaction:
        # Pemanggil meninggalkan transaksi implisit terbuka (mis. UPDATE
        # tanpa commit di atasnya). COMMIT supaya BEGIN IMMEDIATE legal —
        # datanya sendiri sudah valid dan memang harus tersimpan.
        con.commit()
    con.execute("BEGIN IMMEDIATE")
    try:
        taken = {slug_key(r["id"]) for r in
                 con.execute("SELECT id FROM candidate_targets").fetchall()}
        imported = {slug_key(r["id"]) for r in
                    con.execute("SELECT id FROM targets").fetchall()}
        now = now_utc()
        for c in items[:limit]:
            slug = c["slug"]
            if slug_key(slug) in taken or slug_key(slug) in imported:
                continue
            # in_scope_hosts adalah POLA scope (boleh '*.x'), bukan host
            # konkret — normalisasi lewat target_hosts (wildcard dipertahankan,
            # pola berbahaya dibuang gagal-tertutup). Insiden live 19:36:
            # normalize_host langsung menolak '*.shopify.com' sebagai
            # 'label DNS tidak sah' -> 5 scope.violation palsu per kandidat.
            patterns = target_hosts(c["in_scope_hosts"])
            if not patterns:
                invalid += 1
                continue
            # Pola wildcard *.x melengkapi dirinya dengan apex x.
            effective: list[str] = []
            for p in patterns:
                effective.append(p)
                if p.startswith("*."):
                    apex = p[2:]
                    if apex and apex not in effective:
                        effective.append(apex)
            ok_hosts: list[str] = []
            # Host konkret: primary + apex pola wildcard. Pola wildcard itu
            # sendiri TIDAK lewat normalize_host (menolak '*') — sudah sah
            # via target_hosts, dicek langsung saat INSERT.
            concrete = [c["primary_host"]]
            for p in patterns:
                if p.startswith("*.") and p[2:]:
                    concrete.append(p[2:])
            for h in list(dict.fromkeys(concrete)):
                try:
                    normalized = normalize_host(h)
                except ScopeError:
                    rejected_scope += 1
                    insert_scope_violation_event(con, run_id, slug, str(h),
                                                 "host tidak sah")
                    continue
                if is_blocked_host(normalized) or is_store_host(normalized):
                    rejected_scope += 1
                    insert_scope_violation_event(con, run_id, slug, normalized,
                                                 "host terblokir/store")
                    continue
                if not host_in_scope(normalized, effective):
                    rejected_scope += 1
                    insert_scope_violation_event(con, run_id, slug, normalized,
                                                 "di luar scope kandidat")
                    continue
                ok_hosts.append(normalized)
            # Pola wildcard sah (sudah lewat target_hosts) ikut tersimpan di
            # in_scope_hosts — scope gate import (aturan keras #5) memakai
            # pola itu lagi, jadi wildcard tidak boleh hilang.
            ok_hosts = list(dict.fromkeys(ok_hosts + patterns))
            primary_norm = normalize_host_safe(c["primary_host"])
            if not ok_hosts or not primary_norm \
                    or is_blocked_host(primary_norm) or is_store_host(primary_norm) \
                    or not host_in_scope(primary_norm, effective):
                continue
            con.execute(
                "INSERT INTO candidate_targets (id, slug_suffix, platform, name,"
                " primary_host, in_scope_hosts, scope_items, max_payout, age_days,"
                " state, probe_state, source, scope_url, policy_url, last_run_id,"
                " created_at, updated_at)"
                " VALUES (?, NULL, ?, ?, ?, ?, NULL, NULL, NULL,"
                " 'new', 'unprobed', 'llm-triage', NULL, ?, ?, ?, ?)",
                (slug, platform, c["name"], primary_norm,
                 json.dumps(ok_hosts[:40]), c.get("policy_url") or None,
                 run_id, now, now))
            added += 1
        con.commit()
    except Exception:
        con.rollback()
        raise
    return {"added": added, "rejected_scope": rejected_scope,
            "invalid": invalid, "skipped": None}


def normalize_host_safe(h: str) -> str:
    """normalize_host dengan fallback kosong (untuk cek primary lagi)."""
    from controlplane.scope.validator import ScopeError, normalize_host
    try:
        return normalize_host(h)
    except ScopeError:
        return ""


def insert_scope_violation_event(con, run_id: str, slug: str, host: str,
                                 reason: str) -> None:
    """Event scope.violation (append-only) — tanpa payload rahasia."""
    from controlplane.db.queries import insert_event
    insert_event(con, agent_id="discovery", event_type="scope.violation",
                 severity="warn",
                 payload={"slug": slug, "host": host, "reason": reason,
                          "run_id": run_id, "source": "llm-triage"})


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
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (slug, c.get("name") or slug, c.get("platform") or "bugcrowd",
         c.get("asset_type") or "web", primary,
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
