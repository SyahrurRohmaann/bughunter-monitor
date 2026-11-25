"""Verifier: replay deterministik PoC (TN3.3).

Prinsip yang ditegakkan modul ini:

- **Tidak ada jalur ke `valid` tanpa bukti.** Replay hanya *mengisi*
  ``verification_proof`` dan ``raw_request_response``; transisi status tetap
  lewat :mod:`controlplane.db.transitions` (DB CHECK tetap penjaga terakhir).
- **Scope dulu, jaringan kemudian.** Host target replay WAJIB di dalam
  ``in_scope_hosts`` target; bila tidak, request **tidak dikirim** dan
  ``scope.violation`` dicatat (aturan keras #5).
- **Deterministik.** Replay mengirim ulang request yang tersimpan apa adanya
  (method, path, header, body) tanpa penalaran LLM.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

import httpx

from controlplane.api.redact import redact_text
from controlplane.scope.validator import ScopeError, host_in_scope, normalize_host

__all__ = [
    "ReplayResult",
    "parse_raw_request",
    "replay_finding",
    "ReplayRefused",
]

MAX_BODY_BYTES = 256 * 1024

_REQUEST_LINE = re.compile(r"^([A-Z]+)\s+(\S+)\s+HTTP/[0-9.]+$")
_HEADER_LINE = re.compile(r"^([A-Za-z0-9-]+):\s*(.*)$")


class ReplayRefused(Exception):
    """Replay tidak dijalankan. ``reason`` stabil untuk audit/tes."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


@dataclass
class ReplayResult:
    """Hasil replay yang tersimpan sebagai bukti."""

    proof: str
    raw_request_response: str
    status_code: int
    target_host: str
    same_as_original: bool
    headers: dict = field(default_factory=dict)


@dataclass
class ParsedRequest:
    method: str
    path: str
    headers: dict
    body: str


def parse_raw_request(raw: str) -> ParsedRequest:
    """Parse blok HTTP request mentah (format Burp/curl-save).

    Bentuk yang diharapkan::

        GET /path?q=1 HTTP/1.1
        Host: app.example.com
        Authorization: Bearer ...

        <body opsional>

    Raises:
        ReplayRefused: bila request tidak bisa diparse menjadi method+path+Host.
    """
    if not isinstance(raw, str) or not raw.strip():
        raise ReplayRefused("raw_request_empty")

    text = raw.replace("\r\n", "\n")
    head, _, body = text.partition("\n\n")
    lines = [ln for ln in head.split("\n") if ln.strip()]
    if not lines:
        raise ReplayRefused("raw_request_empty")

    m = _REQUEST_LINE.match(lines[0].strip())
    if not m:
        raise ReplayRefused("raw_request_malformed", "baris pertama bukan request line")
    method, path = m.group(1).upper(), m.group(2)

    headers: dict[str, str] = {}
    for line in lines[1:]:
        hm = _HEADER_LINE.match(line.strip())
        if hm:
            headers[hm.group(1)] = hm.group(2).strip()

    if not any(k.lower() == "host" for k in headers):
        raise ReplayRefused("raw_request_no_host")

    return ParsedRequest(method=method, path=path, headers=headers, body=body)


def _host_from_headers(headers: dict) -> str:
    for key, value in headers.items():
        if key.lower() == "host":
            return value
    raise ReplayRefused("raw_request_no_host")


def _build_proof(status: int, expected: int | None, body: str,
                 same: bool, elapsed_ms: int) -> str:
    """Bukti deterministik: status + penanda kesamaan + cuplikan tubuh (diredaksi)."""
    excerpt = redact_text(body[:400]).replace("\n", " ")
    parts = [f"replay HTTP {status}"]
    if expected is not None:
        parts.append(f"expected {expected}")
        parts.append("status-match" if same else "status-mismatch")
    parts.append(f"{elapsed_ms}ms")
    parts.append(f"body-excerpt: {excerpt}")
    return " | ".join(parts)


def replay_finding(finding_row, target_row, *, transport: httpx.BaseTransport | None = None,
                   timeout_s: float = 30.0) -> ReplayResult:
    """Kirim ulang request tersimpan ke host target.

    Args:
        finding_row: baris ``findings`` (butuh ``raw_request_response``).
        target_row: baris ``targets`` (butuh ``in_scope_hosts``).
        transport: seam untuk tes (``httpx.MockTransport``); tidak ada jaringan.
        timeout_s: batas waktu request.

    Raises:
        ReplayRefused: scope/parse/transport. Tidak pernah mengirim request ke
            host di luar scope.
    """
    raw = finding_row["raw_request_response"]
    if not raw or not str(raw).strip():
        raise ReplayRefused("no_raw_request_response")

    parsed = parse_raw_request(str(raw))
    raw_host = _host_from_headers(parsed.headers)

    # --- gerbang scope: SEBELUM jaringan ---
    hosts = target_row["in_scope_hosts"]
    try:
        patterns = json.loads(hosts) if isinstance(hosts, str) else list(hosts or [])
    except (ValueError, TypeError):
        patterns = []
    try:
        host = normalize_host(raw_host)
    except ScopeError as exc:
        raise ReplayRefused("invalid_host", str(exc)) from None

    if not host_in_scope(host, patterns):
        raise ReplayRefused("out_of_scope", host)

    scheme = "https" if any(k.lower() == "x-forwarded-proto"
                            and v.lower() == "https" for k, v in parsed.headers.items()) else "https"
    url = f"{scheme}://{host}{parsed.path}"

    request_headers = {k: v for k, v in parsed.headers.items() if k.lower() != "host"}

    started = _now_ms()
    try:
        with httpx.Client(transport=transport, timeout=timeout_s) as client:
            response = client.request(parsed.method, url, headers=request_headers,
                                      content=parsed.body.encode("utf-8") if parsed.body else None)
    except httpx.TimeoutException:
        raise ReplayRefused("replay_timeout") from None
    except httpx.HTTPError as exc:
        raise ReplayRefused("replay_failed", exc.__class__.__name__) from None
    elapsed_ms = _now_ms() - started

    body = response.text or ""
    if len(body.encode("utf-8")) > MAX_BODY_BYTES:
        body = body[:MAX_BODY_BYTES]

    # Status yang diharapkan: diambil dari baris status di raw_response bila ada.
    expected = _expected_status(str(raw))
    same = expected is None or expected == response.status_code

    proof = _build_proof(response.status_code, expected, body, same, elapsed_ms)
    raw_rr = (
        f"--- REQUEST (replay) ---\n"
        f"{parsed.method} {parsed.path} HTTP/1.1\n"
        + "\n".join(f"{k}: {v}" for k, v in parsed.headers.items())
        + (f"\n\n{parsed.body}" if parsed.body else "")
        + f"\n\n--- RESPONSE ({elapsed_ms}ms) ---\n"
        f"HTTP {response.status_code}\n"
        + "\n".join(f"{k}: {v}" for k, v in response.headers.items())
        + f"\n\n{body}"
    )
    return ReplayResult(
        proof=proof,
        raw_request_response=redact_text(raw_rr),
        status_code=response.status_code,
        target_host=host,
        same_as_original=same,
        headers=dict(response.headers),
    )


def _expected_status(raw: str) -> int | None:
    """Cari 'HTTP/1.1 200' atau 'Status: 200' di blok mentah, bila ada."""
    for pattern in (r"HTTP/[0-9.]+\s+(\d{3})", r"(?i)^\s*status:\s*(\d{3})"):
        m = re.search(pattern, raw, re.MULTILINE)
        if m:
            try:
                return int(m.group(1))
            except ValueError:
                continue
    return None


def _now_ms() -> int:
    import time
    return int(time.monotonic() * 1000)
