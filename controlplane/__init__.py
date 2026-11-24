"""controlplane — control plane pipeline audit keamanan otonom.

Dua proses terpisah berbagi SQLite WAL `control.db`:
- `controlplane.cli api`           : FastAPI di 127.0.0.1:8791 (CP_PORT)
- `controlplane.cli orchestrator`  : daemon penklaim + spawner

Sumber keputusan: docs/00-decision-log.md, docs/00-open-questions.md.
"""

__version__ = "0.1.0"
