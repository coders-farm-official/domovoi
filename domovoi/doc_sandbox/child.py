"""The worker process inside the unit: ``python -m domovoi.doc_sandbox.child MODULE DIR``."""

from __future__ import annotations

import importlib
import sys

from domovoi.doc_sandbox.serve import WORKERS, set_undumpable

if __name__ == "__main__":
    set_undumpable()
    module, folder = sys.argv[1], sys.argv[2]
    if module not in {m for m, _names in WORKERS.values()}:
        sys.exit(2)
    sys.exit(importlib.import_module(module).main([module, folder]))
