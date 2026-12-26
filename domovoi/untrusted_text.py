"""Text a caller chose, on its way to a log.

Nothing from a caller who has shown no credential goes into a warning:
warnings are kept for Settings → System → Health → Recent problems, where
chosen text would read as the house's own words, and enough different lines
push the real ones out. A warning names only what this house already knows;
the rest goes, if at all, to an info line through :func:`shown`.

Stdlib only; importable by both processes.
"""

from __future__ import annotations

import re
from typing import Any

MAX_SHOWN = 80


_ADDRESS = re.compile(
    r"(\[[0-9A-Fa-f:.]{2,45}\]|[A-Za-z0-9.-]{1,63})(:[0-9]{1,5})?\Z")


def address(value: Any) -> str:
    """``value`` when it is shaped like a server's address (``host``,
    ``host:port``, a bracketed IPv6), else a fixed word for it."""
    text = str(value)
    return text if _ADDRESS.match(text) else "(not an address)"


def shown(value: Any, limit: int = MAX_SHOWN) -> str:
    """``value`` as printable ASCII, cut to ``limit``; anything else in it
    becomes ``?``."""
    text = str(value)
    cut = "".join(c if " " <= c <= "~" else "?" for c in text[:limit])
    return cut + ("..." if len(text) > limit else "")
