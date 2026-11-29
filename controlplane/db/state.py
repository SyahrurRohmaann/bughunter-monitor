"""State machine terpusat (T3.1) — transisi legal untuk keempat entitas.

Aturan keras #3: semua transisi state hanya lewat modul ini; `UPDATE ...
SET status` langsung dari handler dilarang. Transisi ilegal → 409 + event
`warn`. Tabel transisi = docs/02-technical-design.md §4 (6.1–6.4).
"""

from __future__ import annotations

from typing import Protocol

# --- targets.status (ADD 6.1) -------------------------------------------------
TARGET_TRANSITIONS: dict[tuple[str | None, str], str] = {
    (None, "queued"): "create",                    # (baru) -> queued
    ("queued", "active"): "claim",                 # claim atomik
    ("active", "completed"): "complete",           # exit 0 + semua area closed
    ("active", "queued"): "cycle_failed",          # siklus gagal, attempt < max
    ("active", "quarantined"): "breaker",          # attempt >= max
    ("active", "blocked"): "gate_pending",         # worker membuat gate pending
    ("blocked", "queued"): "gate_approved",        # gate approved
    ("blocked", "quarantined"): "gate_rejected",   # gate rejected
    ("quarantined", "queued"): "requeue",          # requeue (reset attempts)
    ("completed", "queued"): "rescan",             # rescan manual
    # any -> quarantined (aksi operator + reason wajib), dari status manapun.
    # Catatan: ("active","quarantined") dan ("blocked","quarantined") SUDAH ada di
    # atas dengan trigger aslinya (breaker / gate_rejected). Jangan didefinisikan
    # ulang di sini — kunci duplikat menimpa entri pertama secara diam-diam.
    ("queued", "quarantined"): "operator_quarantine",
    ("completed", "quarantined"): "operator_quarantine",
    ("quarantined", "quarantined"): "operator_quarantine",
}

AREA_TRANSITIONS: dict[tuple[str, str], str] = {
    ("pending", "probed"): "probed",
    ("probed", "closed"): "closed",
    ("pending", "blocked"): "blocked",
    ("probed", "blocked"): "blocked",
    ("blocked", "pending"): "unblocked",
}

FINDING_TRANSITIONS: dict[tuple[str, str], str] = {
    ("draft", "verifying"): "start_verify",
    ("verifying", "valid"): "validate",
    ("verifying", "invalid"): "invalidate",
    ("invalid", "verifying"): "reopen",
    ("valid", "submitted"): "submit",
    # N20: siklus hidup laporan setelah submit (operator). Kategori valid/invalid
    # dikelola kolom `category` terpisah, jadi status bebas bergerak di fase
    # pelaporan selama temuan sudah tervalidasi.
    ("submitted", "accepted"): "accept",
    ("submitted", "duplicate"): "mark_duplicate",
    ("submitted", "out_of_scope"): "mark_out_of_scope",
    ("accepted", "duplicate"): "mark_duplicate",
    ("accepted", "out_of_scope"): "mark_out_of_scope",
    # Reopen laporan yang ditolak pemrogram: kembali ke verifying.
    ("duplicate", "verifying"): "reopen",
    ("out_of_scope", "verifying"): "reopen",
}

GATE_TRANSITIONS: dict[tuple[str, str], str] = {
    ("pending", "approved"): "approve",
    ("pending", "rejected"): "reject",
}


class IllegalTransition(Exception):
    """Transisi tidak ada di tabel → HTTP 409 + event warn."""

    def __init__(self, entity: str, from_status: str | None, to_status: str):
        self.entity = entity
        self.from_status = from_status
        self.to_status = to_status
        super().__init__(f"{entity}: {from_status} -> {to_status} bukan transisi legal")


class EventSink(Protocol):
    """Cara state machine menulis event warn (diinjeksikan pemanggil)."""

    def emit_warn(self, entity: str, from_status: str | None, to_status: str) -> None: ...


def _check(table: dict[tuple[str | None, str], str], entity: str, from_status: str | None, to_status: str) -> str:
    trigger = table.get((from_status, to_status))
    if trigger is None:
        raise IllegalTransition(entity, from_status, to_status)
    return trigger


def check_target(from_status: str | None, to_status: str) -> str:
    return _check(TARGET_TRANSITIONS, "targets", from_status, to_status)


def check_area(from_status: str, to_status: str) -> str:
    return _check(AREA_TRANSITIONS, "target_areas", from_status, to_status)


def check_finding(from_status: str, to_status: str) -> str:
    return _check(FINDING_TRANSITIONS, "findings", from_status, to_status)


def check_gate(from_status: str, to_status: str) -> str:
    return _check(GATE_TRANSITIONS, "gate_approvals", from_status, to_status)
