"""Verifier: replay deterministik, gate otomatis, dan hakim independen.

Semua modul di sini **deterministik** kecuali hakim, yang tetap menerima
callable yang disuntikkan sehingga tes tidak menyentuh jaringan (D-19).
"""

from __future__ import annotations

__all__ = ["replay", "gates", "judge"]
