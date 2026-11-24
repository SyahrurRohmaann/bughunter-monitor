"""Usage file -> usage_counters (T4.8, D-11).

Worker menulis ``--usage-file`` (JSON atau JSONL). Orchestrator membaca
file itu SEKALI per siklus, menulis baris ke ``usage_counters``
(window_start, provider, tokens_in, tokens_out, requests), lalu menghapus
file agar siklus berikutnya tidak membaca ulang. File hanyalah saluran
sementara — bukan penyimpan status (aturan keras #1: status ada di SQLite).
Tepat satu event ``usage.reported`` per pembacaan berhasil.

"Jangan baca dua kali" ditegakkan dua lapis: penanda per siklus
(:func:`start_cycle`) yang tidak bergantung pada berhasil/tidaknya
penghapusan file, plus penghapusan file setelah commit. Dengan begitu file
yang gagal dihapus (mis. permission) tetap tidak dibaca ulang di siklus yang
sama.
"""

from __future__ import annotations

import json
import os

from controlplane.db.conn import get_conn, now_utc
from controlplane.db.queries import insert_event

DEFAULT_USAGE_DIR = os.environ.get("CP_USAGE_DIR", "/tmp")

# Path yang sudah dikonsumsi pada siklus berjalan (direset start_cycle()).
_seen_this_cycle: set[str] = set()

_ALIASES = {
    "tokens_in": ("tokens_in", "input_tokens", "prompt_tokens"),
    "tokens_out": ("tokens_out", "output_tokens", "completion_tokens"),
    "requests": ("requests", "request_count", "calls"),
}


def start_cycle() -> None:
    """Tandai awal siklus baru: file yang sudah dibaca boleh dibaca lagi."""
    _seen_this_cycle.clear()


def read_usage_file(path: str) -> list[dict]:
    """Baca usage file (JSON array, JSON objek, atau JSONL). Return list row.

    Urutan: coba seluruh teks sebagai satu dokumen JSON dulu; bila gagal,
    jatuh ke JSONL per baris. Urutan ini perlu karena JSONL objek selalu
    dimulai dengan ``{`` sehingga deteksi "awalan karakter" saja akan salah
    mengklasifikasikan JSONL sebagai objek tunggal.
    """
    if not path or not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        raw = fh.read()
    if not raw.strip():
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        rows = []
        for line in raw.splitlines():
            line = line.strip()
            if line:
                rows.append(json.loads(line))
        return rows
    return data if isinstance(data, list) else [data]


def _pick(row: dict, field: str) -> int:
    for key in _ALIASES[field]:
        if key in row and row[key] is not None:
            try:
                return max(0, int(row[key]))
            except (TypeError, ValueError):
                return 0
    return 0


def _normalize(row: dict, window_start: str) -> tuple[str, str, int, int, int]:
    provider = str(row.get("provider") or row.get("provider_name") or "unknown")
    return (window_start, provider, _pick(row, "tokens_in"),
            _pick(row, "tokens_out"), _pick(row, "requests"))


def record_usage(path: str, window_start: str | None = None, agent_id: str = "orchestrator") -> dict:
    """Satu kali baca per siklus: insert baris + event usage.reported + hapus file.

    Panggilan kedua untuk path yang sama pada siklus yang sama mengembalikan
    ``skipped`` tanpa INSERT dan tanpa event — file tidak pernah dibaca dua
    kali dalam satu siklus.
    """
    if not path:
        return {"rows": 0, "reported": False, "file": path, "reason": "no-file"}
    if path in _seen_this_cycle:
        return {"rows": 0, "reported": False, "file": path, "reason": "already-read-this-cycle"}
    if not os.path.exists(path):
        return {"rows": 0, "reported": False, "file": path, "reason": "no-file"}

    try:
        rows = read_usage_file(path)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        # File belum lengkap / rusak: jangan hapus, jangan tandai terbaca,
        # coba lagi di siklus berikutnya.
        return {"rows": 0, "reported": False, "file": path,
                "reason": f"parse-error: {exc.__class__.__name__}"}

    _seen_this_cycle.add(path)

    con = get_conn()
    window = window_start or now_utc()
    for r in rows:
        if not isinstance(r, dict):
            continue
        con.execute(
            "INSERT INTO usage_counters (window_start, provider, tokens_in, tokens_out, requests)"
            " VALUES (?, ?, ?, ?, ?)",
            _normalize(r, window),
        )
    insert_event(con, agent_id=agent_id, event_type="usage.reported", severity="info",
                 payload={"usage_file": os.path.basename(path),
                          "rows": len(rows), "window_start": window})
    con.commit()

    removed = False
    try:
        os.remove(path)
        removed = True
    except OSError:
        pass  # penanda _seen_this_cycle tetap mencegah baca ulang di siklus ini

    return {"rows": len(rows), "reported": True, "file": path,
            "window_start": window, "removed": removed}
