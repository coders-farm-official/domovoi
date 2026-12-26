"""Text a caller chose, on its way to a log.

Nothing from a caller who has shown no credential goes into a warning:
warnings are kept for Settings → System → Health → Recent problems, where
chosen text would read as the house's own words, and enough different lines
push the real ones out. A warning names only what this house already knows;
the rest goes, if at all, to an info line through :func:`shown`.

Stdlib only; importable by both processes.
"""

from __future__ import annotations

from typing import Any

MAX_SHOWN = 80


def shown(value: Any, limit: int = MAX_SHOWN) -> str:
    """``value`` as printable ASCII, cut to ``limit``; anything else in it
    becomes ``?``."""
    text = str(value)
    cut = "".join(c if " " <= c <= "~" else "?" for c in text[:limit])
    return cut + ("..." if len(text) > limit else "")
