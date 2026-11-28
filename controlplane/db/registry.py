"""Event registry untuk runtime — satu sumber `event_type` valid.

04-api-spec.md §2: 16 jenis lama + 6 jenis agent runtime (F-19) = 22.
Jenis baru wajib masuk registry sebelum dipakai (aturan keras #8, ADD 8.4).
"""

from __future__ import annotations

EVENT_TYPES: frozenset[str] = frozenset({
    "task.started",
    "task.completed",
    "worker.heartbeat",
    "worker.timeout",
    "worker.killed",
    "tool.call",
    "finding.created",
    "finding.status_changed",
    "gate.blocked",
    "gate.resolved",
    "circuit_breaker_tripped",
    "scope.violation",
    "switch.changed",
    "target.status_changed",
    "orchestrator.recovered",
    "usage.reported",
    # Agent runtime (F-19, 04-api-spec.md §2) — satu baris per jenis.
    "agent.step",
    "model.request",
    "model.response",
    "tool.result",
    "provider.changed",
    "settings.changed",
    # Discovery kandidat (migrasi 006) — event audit trail refill.
    "discovery.run",
    "discovery.intel",
    "discovery.imported",
})

SEVERITIES: frozenset[str] = frozenset({"info", "warn", "error", "critical"})


def is_event_type(value: str) -> bool:
    return value in EVENT_TYPES
