"""Text a caller chose, on its way to a log.

Nothing from a caller who has shown no credential goes into a warning:
warnings are kept for Settings → System → Health → Recent problems, where
chosen text would read as the house's own words, and enough different lines
push the real ones out. A warning names only what this house already knows;
the rest goes, if at all, to an info line through :func:`shown`.

Stdlib only; importable by both processes.
"""

from __future__ import annotations

import ipaddress
import re
from typing import Any

MAX_SHOWN = 80


def address(value: Any) -> str:
    """``value`` when it is an IP address, with or without a port
    (``192.168.1.20:6370``, ``[fd00::1]:6370``); else a fixed phrase. A name
    is words somebody chose ("call.this.number.now" is a fine host name), so
    none is repeated; the server's log has it."""
    text = str(value)
    match = re.fullmatch(r"(?:\[([0-9A-Fa-f:.]{2,45})\]|([0-9.]{7,15}))(?::[0-9]{1,5})?", text)
    if match:
        try:
            ipaddress.ip_address(match.group(1) or match.group(2))
            return text
        except ValueError:
            pass
    return "(a name, which the server's log has)"


def shown(value: Any, limit: int = MAX_SHOWN) -> str:
    """``value`` as printable ASCII, cut to ``limit``; anything else in it
    becomes ``?``."""
    text = str(value)
    cut = "".join(c if " " <= c <= "~" else "?" for c in text[:limit])
    return cut + ("..." if len(text) > limit else "")
