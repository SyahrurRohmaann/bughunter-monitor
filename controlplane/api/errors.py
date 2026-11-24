"""Error kontrak API (04-api-spec.md §1).

Body error: { "error": { "code", "message", "details?" } }.
"""

from __future__ import annotations


class APIError(Exception):
    def __init__(self, status_code: int, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details
