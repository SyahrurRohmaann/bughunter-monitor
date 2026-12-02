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
    # Token bearer tanpa header Authorization di depannya (payload JSON yang
    # hanya memuat potongan header). Ambang 8 karakter menghindari frasa biasa
    # seperti "Bearer token".
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}"), "Bearer <redacted>"),
    (re.compile(r"(?i)(cookie\s*:\s*)[^\n;]+"), r"\1<redacted>"),
    (re.compile(r"(?i)(set-cookie\s*:\s*)[^\n;]+"), r"\1<redacted>"),
    (re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"), "<redacted-jwt>"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "<redacted-akia>"),
    (re.compile(r"\bghp_[A-Za-z0-9]{36}\b"), "<redacted-ghp>"),
    # Header non-standar: nilainya rahasia apa pun bentuknya, bukan hanya `sk-`.
    (re.compile(r"(?i)(?<![A-Za-z0-9_-])(x-api-key|api-key)([\"']?\s*[:=]\s*[\"']?)[^\s,;\"'}]+"),
     r"\1\2<redacted>"),
    # Key=value kredensial dari secret file / body form (aturan keras #6):
    # password=, passwd=, pwd=, email=, user=, username=, login= — nilai
    # hilang utuh. `email=` menutup alamat; user/login hanya saat dipasangkan
    # dengan password= di teks yang sama agar nama field biasa tak termakan.
    (re.compile(r"(?i)\b(pass(word|wd)?|pwd)\s*[:=]\s*[^\s,;&\"'}]+"), "password=<redacted>"),
    (re.compile(r"(?i)\bemail\s*[:=]\s*[^\s,;&\"'}]+"), "email=<redacted>"),
    (re.compile(r"(?i)\b(user(name)?|login)\s*[:=]\s*[^\s,;&\"'}]+\s*[&;]\s*pass(word|wd)?\s*[:=]\s*[^\s,;&\"'}]+"),
     "credentials=<redacted>"),
    # Format nyata memakai segmen bertanda hubung: `sk-ant-api03-…`,
    # `sk-proj-…`, `sk-live_…`. Kelas lama `[A-Za-z0-9]` berhenti di `-`
    # sehingga key tersebut lolos utuh (SA-01). Lookbehind mencegah potongan
    # kata biasa (mis. `task-sk-…`) ikut termakan.
    (re.compile(r"(?<![A-Za-z0-9_-])sk-[A-Za-z0-9_-]{16,}"), "<redacted-sk>"),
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


def redact_payload(value):
    """Redaksi rekursif nilai ``str`` di dalam payload event (F-09, aturan keras #6).

    ``pipeline_events`` append-only — rahasia yang masuk ke sana tidak bisa
    dihapus lewat aplikasi, jadi redaksi harus terjadi SEBELUM insert. Struktur
    (dict/list) dan tipe non-str dikembalikan apa adanya; hanya isi teks yang
    melewati :func:`redact_text`.
    """
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {k: redact_payload(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_payload(v) for v in value]
    if isinstance(value, tuple):
        return tuple(redact_payload(v) for v in value)
    return value


def extract_secret_ref(payload: dict) -> dict:
    """Tandai kredensial mentah di payload gate sebagai butuh `secret_ref`.

    Nama kunci kredensial diberi marker `<secret_ref-required>` — nilainya
    TIDAK disimpan dan TIDAK otomatis ditulis ke file 0600; operator yang
    memindahkan nilainya ke secret file (Q8/aturan keras #6). Return payload
    bersih siap masuk `context_data`/`resolution_data`.
    """
    cleaned = dict(payload)
    for key in ("password", "token", "session", "cookie", "authorization"):
        if key in cleaned and isinstance(cleaned[key], str) and not cleaned[key].startswith(SECRET_REF_PREFIX):
            cleaned[key] = "<secret_ref-required>"
    return cleaned
