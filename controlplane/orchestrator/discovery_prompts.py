"""Render prompt discovery (N17, TN17.2): universal + injeksi blok kategori.

Sumber template ada di tabel `discovery_prompts` (migrasi 008) — bukan file
flat (aturan keras #1). Placeholder: ``{platform}``, ``{category}``, dan
``{hints}`` (isi = blok kategori dari DB, atau penanda kosong). Guard
placeholder tersisa mengikuti pola D-18 di :mod:`controlplane.orchestrator.spawn`:
prompt setengah jadi DITOLAK dengan :class:`ValueError`, bukan dikirim ke
provider.
"""

from __future__ import annotations

import re
import sqlite3

NO_HINTS = "(tanpa hint kategori)"

# Pola sama dengan spawn.py (D-18): placeholder {huruf_underscore}.
_PLACEHOLDER_RE = re.compile(r"\{[a-z_]+\}")
_KNOWN = {"{platform}", "{category}", "{hints}"}


def get_universal_template(con: sqlite3.Connection) -> str | None:
    """Template universal (is_universal=1). None bila belum di-seed."""
    row = con.execute(
        "SELECT template FROM discovery_prompts WHERE is_universal = 1"
        " ORDER BY updated_at DESC LIMIT 1").fetchone()
    return row["template"] if row else None


def get_category_block(con: sqlite3.Connection, category: str) -> str | None:
    """Blok injeksi kategori. None bila kategori tidak terdaftar."""
    if not category:
        return None
    row = con.execute(
        "SELECT template FROM discovery_prompts WHERE category = ?",
        (category.strip().lower(),)).fetchone()
    return row["template"] if row else None


def list_categories(con: sqlite3.Connection) -> list[str]:
    """Kategori yang punya blok, urut alfabet. Universal (NULL) tidak ikut."""
    rows = con.execute(
        "SELECT category FROM discovery_prompts"
        " WHERE category IS NOT NULL ORDER BY category ASC").fetchall()
    return [r["category"] for r in rows]


def render_discovery_prompt(con: sqlite3.Connection, platform: str,
                            category: str | None,
                            jumlah: int | None = None) -> str | None:
    """Render prompt discovery final.

    - Tanpa template universal (belum di-seed) -> None: pemanggil jalan
      jalur feed saja, TIDAK error.
    - Kategori tak dikenal (tidak ada blok di DB) -> fallback universal
      dengan hints ``(tanpa hint kategori)``, bukan exception.
    - Placeholder tersisa setelah substitusi -> ValueError (guard D-18).
    """
    template = get_universal_template(con)
    if template is None:
        return None
    block = get_category_block(con, category) if category else None
    hints = block if block else NO_HINTS
    rendered = (template
                .replace("{platform}", platform)
                .replace("{category}", category or "umum")
                .replace("{jumlah}", str(max(1, int(jumlah or 5))))
                .replace("{hints}", hints))
    leftover = _PLACEHOLDER_RE.search(rendered)
    if leftover:
        raise ValueError("discovery prompt masih punya placeholder tersisa: "
                         f"{leftover.group(0)}")
    return rendered
