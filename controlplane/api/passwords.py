"""Password hashing operator (N18) — pbkdf2_hmac sha256.

- Format tersimpan: ``pbkdf2_sha256$<iterasi>$<salt_hex>$<hash_hex>`` — bisa
  di-parse, iterasi bisa naik tanpa invalidate hash lama.
- Plaintext TIDAK PERNAH di-log atau disimpan (aturan keras #6).
- Fungsi murni: tanpa DB, tanpa I/O, tanpa logging nilai.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

ALGORITHM = "pbkdf2_sha256"
ITERATIONS = 120_000   # minimal (N18); naik boleh, turun tidak
SALT_BYTES = 16


def hash_password(plain: str) -> str:
    """Hash password plaintext -> format parse-able. Salt baru tiap panggilan."""
    salt = secrets.token_bytes(SALT_BYTES)
    digest = hashlib.pbkdf2_hmac("sha256", plain.encode("utf-8"), salt, ITERATIONS)
    return f"{ALGORITHM}${ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(plain: str, stored: str) -> bool:
    """Verifikasi constant-time. Format rusak / algoritma lain -> False."""
    try:
        algorithm, iterations_s, salt_hex, hash_hex = stored.split("$")
    except (ValueError, AttributeError):
        return False
    if algorithm != ALGORITHM:
        return False
    try:
        iterations = int(iterations_s)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except ValueError:
        return False
    if iterations < 1 or not salt or not expected:
        return False
    actual = hashlib.pbkdf2_hmac("sha256", plain.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(actual, expected)
