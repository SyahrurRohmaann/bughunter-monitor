"""Entry point proses agent: ``python -m controlplane.agent.loop --run-id <id>``."""

from __future__ import annotations

import sys

from controlplane.agent.loop import main

if __name__ == "__main__":
    sys.exit(main())
