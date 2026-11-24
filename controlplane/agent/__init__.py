"""Agent runtime: loop OpenAI-compatible dengan tool calling.

Modul ini menggantikan runtime Hermes (F-18). Titik masuk:

    python -m controlplane.agent.loop --run-id <id>

Lihat :mod:`controlplane.agent.loop` untuk urutan langkah.
"""

from __future__ import annotations

__all__ = ["client", "tools", "loop", "prompt"]
