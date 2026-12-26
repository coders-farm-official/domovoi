"""Whether a global IPv6 address is on this server's own link.

Many home networks give every device a global IPv6 address, so "global" does
not mean "from the internet": a phone on the house Wi-Fi can have one. It is
home when it falls in the ``/64`` of a global address on one of the server's
own interfaces.

Read from the operating system (``psutil``, on Linux, WSL, macOS and Windows)
and kept for :data:`CACHE_SEC`, so a prefix the provider changes is picked up.
Tunnel interfaces are skipped: what is on the far side of a tunnel is not the
house. A prefix is always taken as ``/64``, the size a home subnet has, so an
address handed out as ``/128`` still names the right one.

What it can't see, and then answers no: a server with no global IPv6 of its
own, a house with several ``/64`` networks (another VLAN), and the Mac
install, whose core runs in a VM that doesn't hold the home prefix.

Stdlib plus psutil (read lazily); importable by both processes.
"""

from __future__ import annotations

import ipaddress
import logging
import socket
import time

log = logging.getLogger(__name__)

CACHE_SEC = 60.0
#: Interfaces that lead somewhere else (by the start of their name).
TUNNEL_PREFIXES = (
    "tun", "utun", "tap", "wg", "tailscale", "nordlynx", "zt", "sit", "he-ipv6",
    "ppp", "ipsec", "gif", "stf", "teredo", "isatap",
)
_GLOBAL_UNICAST = ipaddress.IPv6Network("2000::/3")
_TEREDO = ipaddress.IPv6Network("2001::/32")

_clock = time.monotonic
_cache: tuple[float, frozenset[ipaddress.IPv6Network]] | None = None


def _global_prefix(address: str) -> ipaddress.IPv6Network | None:
    try:
        ip = ipaddress.IPv6Address(address.split("%", 1)[0])
    except ValueError:
        return None
    if ip not in _GLOBAL_UNICAST or ip.sixtofour is not None or ip in _TEREDO:
        return None
    return ipaddress.IPv6Network((int(ip) >> 64 << 64, 64))


def _read() -> frozenset[ipaddress.IPv6Network]:
    import psutil

    found = set()
    for name, addresses in psutil.net_if_addrs().items():
        if name.lower().startswith(TUNNEL_PREFIXES):
            continue
        for entry in addresses:
            if entry.family != socket.AF_INET6:
                continue
            prefix = _global_prefix(entry.address or "")
            if prefix is not None:
                found.add(prefix)
    return frozenset(found)


def prefixes() -> frozenset[ipaddress.IPv6Network]:
    """The server's own global ``/64`` networks. Empty when the interfaces
    can't be read, so nothing is taken for on-link by guess."""
    global _cache
    now = _clock()
    if _cache is not None and now - _cache[0] < CACHE_SEC:
        return _cache[1]
    try:
        found = _read()
    except Exception as e:  # noqa: BLE001 — psutil missing or refused
        log.warning("couldn't read this server's addresses: %s", type(e).__name__)
        found = frozenset()
    _cache = (now, found)
    return found


def is_on_link(address: ipaddress.IPv6Address) -> bool:
    return any(address in network for network in prefixes())


def reset() -> None:
    """Tests: read the interfaces again."""
    global _cache
    _cache = None
