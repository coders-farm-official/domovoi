"""Whether a request comes from this PC itself: the rule the Windows tray's
loopback routes share.

The tray on a Windows install reaches the core and the dashboard in WSL
through mirrored networking's loopback (hostAddressLoopback), where a
Windows process's 127.0.0.1 arrives as 127.0.0.1; a phone or a laptop on
the LAN arrives as its own address. So a route that answers only "the tray
on the server's own PC" (the satellite card's one-time pass,
``web/backend/api/satellite_media.py``; the Windows update's state and
results, ``domovoi/windows_side.py``) answers a loopback TCP peer only.

The peer is rewritten from ``X-Forwarded-For`` when a loopback peer sends
one: by uvicorn on a Linux server, and on a WSL host only for the
dashboard, which proves itself (domovoi/web_hop.py, WIN-7). The web process
forwards each dashboard caller's address that way, so with any forwarding
header present the peer can't be taken at its word: such a request is never
"this PC". Nor is one whose ``Host`` isn't this machine's loopback: a proxy
or tunnel on the PC connects from loopback but passes on the name the visitor
used. The tray, the Mac app's helper and a browser at ``http://localhost`` or
``http://127.0.0.1`` send a loopback ``Host`` and no forwarding header.

What this can't see: a proxy or tunnel on the PC that keeps the upstream's
own loopback ``Host`` and adds no header at all (a bare nginx ``proxy_pass``
to ``127.0.0.1``), and any plain TCP forwarder (``netsh portproxy``,
``socat``, ``ssh -R``), looks like this PC (docs/SECURITY_PRIVACY.md).

Every Windows account on the PC shares that loopback: the shared-PC trust
boundary in docs/WINDOWS_HOST.md. A route that relies on this check alone
must not do more than that boundary allows.

Stdlib only; importable by both processes.
"""

from __future__ import annotations

import ipaddress
from typing import Any
from urllib.parse import urlsplit

from domovoi import home_address, onlink

#: Headers a proxy adds to say who it relays for, or that it relays at all.
FORWARDING_HEADERS = (
    "x-forwarded-for", "forwarded", "x-real-ip", "x-forwarded-host",
    "x-forwarded-proto", "via", "cf-connecting-ip", "true-client-ip",
)


def from_a_public_page(headers: Any) -> bool:
    """Whether a browser says the request comes from a page that isn't at
    home: an ``Origin`` or ``Referer`` naming a public name or address. A
    proxy on the server that adds nothing still passes these on, and the
    page it serves has its own public name in them. Home is a private,
    loopback or on-link address, a single-label name or a home suffix
    (``.local``, ``.lan``, ...); a name the household listed in
    ``TRUSTED_HOSTS`` is not enough, since a published proxy's name has to be
    listed there. ``null`` says nothing; anything unreadable is public.

    A page load from elsewhere with no ``Origin`` is left alone: its ``Referer`` is the page
    the link was on, so a link to Domovoi from anywhere else would be
    refused. Reads and changes the loaded page makes are still judged."""
    navigating = ((headers.get("sec-fetch-mode") or "").lower() == "navigate"
                  and (headers.get("sec-fetch-site") or "").lower() != "same-origin")
    for name in ("origin",) if navigating else ("origin", "referer"):
        value = (headers.get(name) or "").strip()
        if not value or value.lower() == "null":
            continue
        try:
            host = urlsplit(value).hostname
        except ValueError:
            return True
        if not host or not _home_name(host):
            return True
    return False


def _home_name(host: str) -> bool:
    if home_address.plain_http_permitted(host):
        return True
    try:
        ip = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        # One label (``domovoi``, a browser extension's id) can't be bought.
        return "." not in host
    return ip.version == 6 and onlink.is_on_link(ip)


def loopback_host_header(request: Any) -> bool:
    """Whether the ``Host`` the request was made to names this machine
    itself. A missing one doesn't."""
    host = (request.headers.get("host") or "").strip().lower()
    if host.startswith("["):
        host = host[1:].partition("]")[0]
    elif host.count(":") == 1:
        host = host.partition(":")[0]
    return host == "localhost" or _loopback(host)


def from_this_pc(request: Any) -> bool:
    """True when the TCP peer is this machine's loopback, the request was made
    to a loopback ``Host``, nothing in it says it was relayed and no public
    page sent it."""
    if any(request.headers.get(h) is not None for h in FORWARDING_HEADERS):
        return False
    if from_a_public_page(request.headers):
        return False
    if not loopback_host_header(request):
        return False
    host = request.client.host if request.client else ""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback


def _loopback(host: str) -> bool:
    try:
        ip = ipaddress.ip_address(host.strip())
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback


def relayed_from_this_pc(request: Any) -> bool:
    """True when the caller is on this machine, directly or through the
    dashboard on it: the TCP peer is loopback (after uvicorn has taken a
    loopback peer's X-Forwarded-For as the client) and every address an
    X-Forwarded-For names is loopback too. The web process relays its
    caller's address that way, so a phone on the LAN reaching the core
    through the dashboard is not "this PC". Any other forwarding header
    refuses. Only as strong as the shared-PC boundary: any program on this
    PC can claim to relay for 127.0.0.1."""
    if any(request.headers.get(h) is not None
           for h in FORWARDING_HEADERS if h != "x-forwarded-for"):
        return False
    if not loopback_host_header(request) or from_a_public_page(request.headers):
        return False
    host = request.client.host if request.client else ""
    if not _loopback(host):
        return False
    xff = request.headers.get("x-forwarded-for")
    if xff and not all(_loopback(part) for part in xff.split(",")):
        return False
    return True
