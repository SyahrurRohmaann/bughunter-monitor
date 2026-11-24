"""Redaksi rahasia otomatis saat ingest (T5.1, F-09).

Pola: Authorization, Cookie, Set-Cookie, JWT, AKIA, ghp_, sk-, private key.
Kredensial gate hanya sebagai secret_ref ke file 0600 di luar DB (Q8).
"""

from __future__ import annotations

import re

PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Authorization: <scheme> <credential> — skema DAN kredensial harus hilang.
    # Regresi: pola lama hanya menghapus kata pertama ("Bearer") dan membiarkan
    # token sesudahnya terbaca.
    (re.compile(r"(?i)(authorization\s*:\s*)(?:[A-Za-z]+\s+)?[^\s,]+"), r"\1<redacted>"),
    (re.compile(r"(?i)(cookie\s*:\s*)[^\n;]+"), r"\1<redacted>"),
    (re.compile(r"(?i)(set-cookie\s*:\s*)[^\n;]+"), r"\1<redacted>"),
    (re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"), "<redacted-jwt>"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "<redacted-akia>"),
    (re.compile(r"\bghp_[A-Za-z0-9]{36}\b"), "<redacted-ghp>"),
    (re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"), "<redacted-sk>"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "<redacted-key>"),
]

SECRET_REF_PREFIX = "file://"


def redact_text(text: str) -> str:
    """Ganti kredensial dengan marker <redacted-*> sebelum simpan / log."""
    if not text:
        return text
    out = text
    for pattern, replacement in PATTERNS:
        out = pattern.sub(replacement, out)
    return out


def extract_secret_ref(payload: dict) -> dict:
    """Bila payload mengandung kredensial, pindahkan ke secret_ref file 0600.

    Return payload bersih; kredensial mentah tidak pernah ke DB (aturan keras #6).
    """
    cleaned = dict(payload)
    for key in ("password", "token", "session", "cookie", "authorization"):
        if key in cleaned and isinstance(cleaned[key], str) and not cleaned[key].startswith(SECRET_REF_PREFIX):
            cleaned[key] = "<secret_ref-required>"
    return cleaned
