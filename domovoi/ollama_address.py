"""The URL a client dials for a configured Ollama address.

The Ollama library reads an address without a scheme as ``http`` on port
11434, and an empty one as ``OLLAMA_HOST``. Every client and every gate
takes the address from :func:`dialled`, so what is judged is what is dialled
(``domovoi/model_place.py``). Standard library only."""

from __future__ import annotations

import os
from urllib.parse import urlsplit


def dialled(url: object) -> str:
    """``url`` written out as ``ollama``'s client reads it (its
    ``_parse_host``; the test compares them)."""
    text = str(url or "").strip() or os.environ.get("OLLAMA_HOST", "").strip()
    scheme, sep, rest = text.partition("://")
    port = 11434
    if not sep:
        scheme, rest = "http", text
    elif scheme == "http":
        port = 80
    elif scheme == "https":
        port = 443
    try:
        parts = urlsplit(f"{scheme}://{rest}")
        port = parts.port or port
    except ValueError:
        return text
    host = parts.hostname or "127.0.0.1"
    if ":" in host:
        host = f"[{host}]"
    # A name and password stay: a proxy in front of Ollama may want them.
    if "@" in parts.netloc:
        host = f"{parts.netloc.rsplit('@', 1)[0]}@{host}"
    path = parts.path.strip("/")
    return f"{scheme}://{host}:{port}" + (f"/{path}" if path else "")
