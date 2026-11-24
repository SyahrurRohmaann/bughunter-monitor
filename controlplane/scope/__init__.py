"""Lapisan scope: validasi glob host sebelum tool berjaringan (hard rule #5)."""

from __future__ import annotations

from controlplane.scope.validator import (
    ScopeError,
    extract_host,
    host_in_scope,
    normalize_host,
    target_hosts,
)

__all__ = [
    "ScopeError",
    "extract_host",
    "host_in_scope",
    "normalize_host",
    "target_hosts",
]
