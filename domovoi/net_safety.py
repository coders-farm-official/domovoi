"""Outbound URL safety — the one gate every server-side fetch of a
caller-chosen URL goes through (design §7.3, outbound-fetch tier).

Several features make the server fetch a URL somebody else picked: a
podcast feed and its enclosures, a news feed, a radio station's stream
(the browser proxy and the ffmpeg sampler), an Ollama registry for a
model pull. Each of those used to carry its own partial check, or none.
This module is the single answer for all of them:

* :func:`check_outbound_url` / :func:`is_safe_outbound_url` — scheme
  allowlist (``http`` / ``https`` only), every hostname resolved, and the
  URL refused when ANY address it resolves to is loopback, link-local,
  RFC 1918 private, CGNAT (100.64/10), IPv6 ULA, multicast, reserved or
  unspecified. IPv4-mapped / 6to4 / NAT64 IPv6 addresses are unwrapped
  and judged by the IPv4 they carry. Shorthand literals (``127.1``,
  ``0x7f000001``, ``2130706433``) are parsed the way a resolver would,
  so they are judged as the address they denote.
* :func:`vet_outbound_url` — the same check, returning what it learned
  as an :class:`OutboundTarget`: the host as written and the addresses it
  judged, which are the only addresses a fetcher may connect to.
* :func:`open_stream` / :func:`fetch_bytes` (+ sync twins) — httpx
  fetchers that connect to the address the check judged (never to the
  name again — see below) and never follow a redirect themselves: each
  hop's target is run through the same check first, at most
  :data:`MAX_REDIRECTS` hops, and a byte cap is enforced while reading.
* :func:`parse_allow_entries` — the ONE escape hatch, and it belongs to
  the person who owns the box: ``OUTBOUND_ALLOW_HOSTS``
  (``settings.outbound_allow_hosts``) names specific endpoints that may
  be fetched even though they sit in a blocked range. **Empty by
  default**, so a fresh install and every production box behave exactly
  as they did before the key existed. Read here and nowhere else, so the
  poller, the web API and plugin fetchers all honour one list.

The check and the connection use ONE resolution. A verdict alone is not
enough: an HTTP client handed the URL would look the name up a second
time when it connects, and a name whose authoritative server answers
differently on each query (DNS rebinding — a public address for the
check, ``127.0.0.1`` or a LAN address for the connect) would pass the
check and reach the inside. So :func:`vet_outbound_url` keeps the
addresses it judged and :func:`open_stream` connects to one of THOSE: the
request's URL host becomes the literal address (a literal is never looked
up again), the URL's name is kept for the ``Host`` header and, over
https, for the TLS server name (SNI, and the name the certificate is
verified against), so the site sees the ordinary request. The response
still reports the URL by name (``response.url``, ``FetchResult.url``),
and every redirect hop is vetted and pinned the same way. Two things are
connected by name, deliberately: an ``OUTBOUND_ALLOW_HOSTS`` endpoint
(matched as written — the operator named it, and the check does not
resolve it) and whatever a tool that opens its own connection (the radio
sampler's ffmpeg) is handed; :func:`resolve_final_target` gives such a
caller the vetted address of the final hop. The fetchers build a client
per fetch, so two fetches never share a connection; but the redirect hops
of one :func:`open_stream` call share the caller's client, and httpcore
keys its pool by the literal address. Within one call, two https hops
whose names share an address reuse the first hop's TLS connection, so the
second name's certificate is not checked; each hop's address is still
vetted (REV-21, docs/SECURITY_PRIVACY.md; the fix is a fresh client per
hop when the name changes).

Resolution happens in :func:`resolve_host`, a module-level function so
tests patch it instead of touching DNS. A name that does not resolve is
refused for a fetch — nothing can be said about where it would go — but
allowed by ``require_resolution=False``, which the endpoints that merely
STORE a URL pass: a household offline (or a feed whose DNS is down) must
still be able to save a subscription, and the fetch itself re-checks with
resolution before a byte moves.

The internet answer (``INTERNET_ACCESS``, :mod:`domovoi.egress`) sits in
front of the address rules: under ``never`` a fetch of any host that is
not on this network is refused with ``egress.TURNED_OFF_REASON`` BEFORE
the name is resolved (a DNS query is egress too), and the store-only
form judges the URL as written without resolving it, so a household can
still save a feed address. Loopback, private and LAN names go on to the
rules below exactly as before. So every caller of this module refuses
under ``never`` with no code of its own.

Importable by the web process (this module is re-exported through
:mod:`domovoi.webkit` for plugin web modules and :mod:`domovoi.sdk` for
plugin core modules) — so it depends on stdlib + httpx only, and reads
:mod:`domovoi.config` lazily (inside :func:`configured_allow_hosts`,
tolerating an ImportError) rather than at import time. :mod:`domovoi.egress`
imports this module, so this one imports it lazily, inside the functions.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
import time
from dataclasses import dataclass
from typing import Any, Iterable
from urllib.parse import urljoin, urlsplit

log = logging.getLogger(__name__)

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

ALLOWED_SCHEMES: frozenset[str] = frozenset({"http", "https"})
MAX_REDIRECTS = 5

#: A whole fetch's budget in :func:`fetch_bytes`, in multiples of its
#: ``timeout`` (which httpx applies per read): a body that arrives a byte
#: at a time never trips the per-read timeout.
FETCH_DEADLINE_TIMEOUTS = 4

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

# Address space the server must never fetch from, whatever a hostname
# resolves to. Kept explicit (rather than ``ip.is_private``) so the rule is
# readable and stable across Python releases; the documentation ranges
# (TEST-NET-1/2/3, 2001:db8::/32) are deliberately NOT here — they are
# unroutable placeholders, and tests use them as "some public address".
_BLOCKED_V4: tuple[ipaddress.IPv4Network, ...] = tuple(
    ipaddress.IPv4Network(n)
    for n in (
        "0.0.0.0/8",        # "this" network / unspecified
        "10.0.0.0/8",       # RFC 1918
        "100.64.0.0/10",    # CGNAT shared address space
        "127.0.0.0/8",      # loopback
        "169.254.0.0/16",   # link-local (incl. cloud metadata endpoints)
        "172.16.0.0/12",    # RFC 1918
        "192.0.0.0/24",     # IETF protocol assignments
        "192.168.0.0/16",   # RFC 1918
        "198.18.0.0/15",    # benchmarking
        "224.0.0.0/4",      # multicast
        "240.0.0.0/4",      # reserved + limited broadcast
    )
)
_BLOCKED_V6: tuple[ipaddress.IPv6Network, ...] = tuple(
    ipaddress.IPv6Network(n)
    for n in (
        "::/128",           # unspecified
        "::1/128",          # loopback
        "::/96",            # IPv4-compatible (deprecated)
        "fc00::/7",         # unique local
        "fe80::/10",        # link-local
        "ff00::/8",         # multicast
    )
)
_NAT64 = ipaddress.IPv6Network("64:ff9b::/96")
# A known limit (docs/SECURITY_PRIVACY.md): a GLOBAL IPv6 address counts as
# public, the server's own and its LAN neighbours' included. Nothing here
# reads the prefixes on the server's interfaces.


# ─── Errors ───────────────────────────────────────────────────────────────


class OutboundFetchError(ValueError):
    """Base for everything the safe fetchers refuse to do."""


class UnsafeOutboundURL(OutboundFetchError):
    """The URL (or a redirect target) fails :func:`check_outbound_url`."""

    def __init__(self, url: str, reason: str) -> None:
        super().__init__(f"{reason}: {url}")
        self.url = url
        self.reason = reason


class TooManyRedirects(OutboundFetchError):
    """More than :data:`MAX_REDIRECTS` hops, or a redirect without a target."""


class ResponseTooLarge(OutboundFetchError):
    """The body exceeded the caller's byte cap."""

    def __init__(self, url: str, max_bytes: int) -> None:
        super().__init__(f"response exceeds {max_bytes} bytes: {url}")
        self.url = url
        self.max_bytes = max_bytes


class UnsupportedContentEncoding(OutboundFetchError):
    """The body came in a Content-Encoding the fetcher does not read:
    anything but none or exactly one of gzip / x-gzip / deflate (and, for
    :func:`iter_capped`, anything but none)."""

    def __init__(self, url: str, encoding: str) -> None:
        super().__init__(f"unsupported content encoding {encoding!r}: {url}")
        self.url = url
        self.encoding = encoding


def _content_codings(response: Any) -> list[str]:
    """The response's Content-Encoding as a list of codings, lower case,
    ``identity`` left out (it is no coding)."""
    header = response.headers.get("content-encoding") or ""
    return [c for c in (p.strip().lower() for p in header.split(",")) if c and c != "identity"]


# ─── Address classification ───────────────────────────────────────────────


def is_public_address(address: IPAddress | str) -> bool:
    """True when ``address`` is somewhere the server may fetch from.
    IPv6 addresses that embed an IPv4 (mapped, 6to4, NAT64) are judged by
    the IPv4 they carry."""
    ip = ipaddress.ip_address(address) if isinstance(address, str) else address
    if ip.version == 6:
        embedded = ip.ipv4_mapped
        if embedded is None and ip in _NAT64:
            embedded = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if embedded is None:
            embedded = ip.sixtofour
        if embedded is not None:
            return is_public_address(embedded)
        return not any(ip in net for net in _BLOCKED_V6)
    return not any(ip in net for net in _BLOCKED_V4)


def is_home_peer(host: str | None) -> bool:
    """Whether a caller's address is on the home network, for the routes
    that are "home network only" (calls at home, 1.6.0): any address
    :func:`is_public_address` doesn't call public — private ranges,
    loopback, link-local, and the 100.64.0.0/10 shared range (a Tailscale
    tailnet counts as home). An address that can't be read is NOT home:
    the check fails closed. The core and the web both use this one rule.

    Its limit: on a house whose core sits behind a NAT or a port proxy (the
    Windows install's WSL distro, a Docker port mapping) every caller looks
    private, so there "home only" rests on the household token, the device
    key and the ring key, not on the address."""
    raw = (host or "").strip()
    if raw.startswith("[") and raw.endswith("]"):
        raw = raw[1:-1]
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError:
        return False
    if ip.version == 6:
        # Only the IPv4-mapped form is the IPv4 itself. A 6to4 or NAT64
        # address merely carries one (the outbound rule above judges it by
        # what it carries, the right way round for a fetch): as a CALLER it
        # comes from outside, whatever IPv4 is inside (R8M-ROOMS-5).
        mapped = ip.ipv4_mapped
        if mapped is not None:
            return not is_public_address(mapped)
        if ip in _NAT64 or ip.sixtofour is not None:
            return False
    return not is_public_address(ip)


def url_without_secrets(url: str | None) -> str:
    """``url`` as ``scheme://host[:port]/path``: no user info, query or
    fragment, which is where a private feed carries its per-subscriber
    token. For log lines and open reads."""
    if not url:
        return ""
    try:
        parts = urlsplit(str(url))
        host = parts.hostname or ""
        port = parts.port
    except ValueError:
        return "<unreadable url>"
    if ":" in host:
        host = f"[{host}]"
    netloc = f"{host}:{port}" if port else host
    if not parts.scheme:
        return netloc + parts.path
    return f"{parts.scheme}://{netloc}{parts.path}"


def parse_ip_literal(host: str) -> IPAddress | None:
    """The address a host string denotes when it is an IP literal — in the
    canonical dotted / colon form OR any shorthand ``inet_aton`` accepts
    (``127.1``, ``0x7f000001``, ``0177.0.0.1``, ``2130706433``). None when
    it is a name."""
    host = host.strip()
    if not host:
        return None
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    try:
        packed = socket.inet_aton(host)
    except OSError:
        return None
    return ipaddress.IPv4Address(packed)


def resolve_host(host: str) -> list[IPAddress]:
    """Every address ``host`` resolves to (A + AAAA), deduplicated. Empty
    when it does not resolve. Module-level so tests substitute a fake."""
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError, OSError):
        return []
    out: list[IPAddress] = []
    for _family, _type, _proto, _canon, sockaddr in infos:
        try:
            ip = ipaddress.ip_address(sockaddr[0])
        except ValueError:
            continue
        if ip not in out:
            out.append(ip)
    return out


def _addresses_for(host: str) -> list[IPAddress]:
    literal = parse_ip_literal(host)
    if literal is not None:
        return [literal]
    return resolve_host(host)


# ─── The admin's allowlist ────────────────────────────────────────────────
#
# MATCHING SEMANTICS — decided deliberately, and the reason is the whole
# point of the key:
#
#  * An entry is ``host`` or ``host:port``; an IPv6 literal is bracketed
#    (``[::1]`` / ``[::1]:6391``). Several entries are separated by commas
#    (whitespace around each is ignored). Anything else — a scheme, a
#    path, a wildcard, a port that is not 1..65535 — is IGNORED with a log
#    line, never half-honoured.
#  * The entry is matched against the host **as it is written in the
#    URL**, NOT against the addresses that host resolves to. This is the
#    security-critical half: matching on the resolved address would mean
#    that allowlisting ``127.0.0.1:6391`` also allowlists any
#    attacker-chosen name that happens to resolve to 127.0.0.1 — a DNS
#    rebinding hole opened by a convenience key. So an entry permits
#    exactly the host string it names, and a name still has to be named.
#  * Comparison is EXACT after normalisation (lower-cased, one trailing
#    dot removed, brackets stripped). No substring, no suffix, no
#    subdomain: ``fixtures.example.com`` does not permit
#    ``evil.fixtures.example.com`` and ``127.0.0.1`` does not permit
#    ``127.0.0.10``.
#  * An IP literal is normalised to the canonical text of the address it
#    denotes, so ``127.1`` and ``0x7f000001`` match the entry
#    ``127.0.0.1``. They are spellings of the same endpoint, and an entry
#    names an endpoint — this grants nothing the entry did not already.
#  * The port compared is the EFFECTIVE port: the one in the URL, else 80
#    for http and 443 for https. ``127.0.0.1:6391`` therefore does not
#    permit ``127.0.0.1:9999``. An entry with no port permits every port
#    on that host — a bigger hammer, offered because it is sometimes what
#    an operator means, and documented as such.
#  * A match skips the localhost-by-name rule, the resolution
#    requirement, and the address ranges — and NOTHING else. The scheme
#    allowlist, the redirect re-check (each hop is judged by this same
#    rule), the byte cap and the malformed-URL refusals are untouched.
#
# The list is server configuration: it is read from the process
# environment / ``.env`` only. It is deliberately absent from
# ``config_schema.EDITABLE_FIELDS``, so no HTTP request — not even an
# admin's — can add an entry.

AllowEntry = tuple[str, int | None]

_DEFAULT_PORTS: dict[str, int] = {"http": 80, "https": 443}

# Parsed entries cached against the raw settings string, so a hot edit is
# picked up on the next call without re-parsing on every URL checked.
_allow_cache: tuple[str, tuple[AllowEntry, ...]] = ("", ())


def configured_allow_hosts() -> str:
    """The raw ``outbound_allow_hosts`` setting, read from the live
    settings singleton at call time (so a change applies without a
    restart). Empty — the default — when the key is unset, and also when
    :mod:`domovoi.config` cannot be imported at all, which is how a
    sandboxed plugin web module gets the SAFE answer rather than an
    exception."""
    try:
        from domovoi.config import settings
    except Exception:  # pragma: no cover — sandboxed import guard
        return ""
    return str(getattr(settings, "outbound_allow_hosts", "") or "")


def _canonical_host(host: str) -> str:
    """The comparison form of a host: lower-cased, one trailing dot
    dropped, IPv6 brackets stripped, and — when the result is an IP
    literal in any spelling a resolver accepts — the canonical text of
    the address it denotes."""
    host = host.strip().lower()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    if host.endswith("."):
        host = host[:-1]
    literal = parse_ip_literal(host)
    return str(literal) if literal is not None else host


def _split_entry(entry: str) -> AllowEntry | None:
    """``"host"`` / ``"host:port"`` / ``"[v6]"`` / ``"[v6]:port"`` split
    into a canonical host and an optional port. None when the text is not
    one of those shapes."""
    text = entry.strip()
    if not text or "/" in text or "\\" in text or "*" in text or "@" in text:
        return None
    port_text = ""
    if text.startswith("["):
        close = text.find("]")
        if close == -1:
            return None
        host, rest = text[: close + 1], text[close + 1 :]
        if rest:
            if not rest.startswith(":"):
                return None
            port_text = rest[1:]
    elif text.count(":") == 1:
        host, _, port_text = text.partition(":")
    else:
        # No colon (a name or IPv4), or several (a bare IPv6 literal).
        host = text
    host = _canonical_host(host)
    if not host:
        return None
    if not port_text:
        return (host, None)
    if not port_text.isdigit():
        return None
    port = int(port_text)
    if not 1 <= port <= 65535:
        return None
    return (host, port)


def parse_allow_entries(raw: str) -> tuple[AllowEntry, ...]:
    """``OUTBOUND_ALLOW_HOSTS`` text → the entries it names. Unparseable
    entries are dropped with a log line rather than guessed at."""
    entries: list[AllowEntry] = []
    bad: list[str] = []
    for chunk in str(raw or "").replace(";", ",").split(","):
        if not chunk.strip():
            continue
        parsed = _split_entry(chunk)
        if parsed is None:
            bad.append(chunk.strip())
        elif parsed not in entries:
            entries.append(parsed)
    if bad:
        log.warning(
            "outbound_allow_hosts: ignoring %d unusable entr%s (%s) — "
            "each entry must be a bare host or host:port, e.g. "
            "127.0.0.1:6391 or fixtures.example.com",
            len(bad), "y" if len(bad) == 1 else "ies", ", ".join(repr(b) for b in bad),
        )
    if entries:
        # A relaxation of the outbound gate is worth a line in the log
        # somebody reads after an incident.
        log.warning(
            "outbound_allow_hosts: %d endpoint(s) may be fetched despite "
            "resolving into a blocked range: %s",
            len(entries),
            ", ".join(h if p is None else f"{h}:{p}" for h, p in entries),
        )
    return tuple(entries)


def allow_entries() -> tuple[AllowEntry, ...]:
    """The configured allowlist, parsed (and cached against the raw
    string). Empty by default."""
    global _allow_cache
    raw = configured_allow_hosts()
    if _allow_cache[0] != raw:
        _allow_cache = (raw, parse_allow_entries(raw))
    return _allow_cache[1]


def is_allowlisted_endpoint(host: str, port: int | None, scheme: str = "http") -> bool:
    """Whether the admin named this exact endpoint in
    ``OUTBOUND_ALLOW_HOSTS``. ``host`` is the host as written in the URL —
    never a resolved address (see the note above)."""
    entries = allow_entries()
    if not entries:
        return False
    candidate = _canonical_host(host)
    if not candidate:
        return False
    effective = port if port is not None else _DEFAULT_PORTS.get(scheme.lower())
    for entry_host, entry_port in entries:
        if entry_host != candidate:
            continue
        if entry_port is None or entry_port == effective:
            return True
    return False


# ─── The check ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class OutboundTarget:
    """What :func:`vet_outbound_url` learned about a URL it passed.

    ``addresses`` are the addresses the check resolved and judged — the
    ONLY addresses a fetcher may open a connection to for this URL (see
    :func:`open_stream`). It is empty when the check deliberately did not
    resolve the name: an operator-allowlisted endpoint (matched by the
    host as written — the operator named it, so it is connected by that
    name), or a store-only check (``require_resolution=False``) of a host
    that could not be resolved right now. Of those, only the allowlisted
    endpoint is ever fetched."""

    url: str                            # as given, stripped
    scheme: str                         # "http" / "https"
    host: str                           # as written, lower-cased, no trailing dot
    port: int                           # effective: the URL's, else 80 / 443
    addresses: tuple[IPAddress, ...]

    @property
    def pinned(self) -> bool:
        """Whether a fetcher connects to :attr:`addresses` (True) or to
        the name as written (False: allowlisted)."""
        return bool(self.addresses)


def vet_outbound_url(url: str, *, require_resolution: bool = True) -> OutboundTarget:
    """The outbound-URL check, returning what it learned (an
    :class:`OutboundTarget`) when ``url`` may be fetched and raising
    :class:`UnsafeOutboundURL` — ``egress.InternetTurnedOff`` when the
    internet answer refused it — with the reason otherwise.
    :func:`check_outbound_url` is the same check answering None / reason.

    Refuses: a scheme other than http/https, a missing or malformed host,
    ``localhost`` (and ``*.localhost``), any address — literal or
    resolved — outside the public space (see :func:`is_public_address`),
    and, unless ``require_resolution`` is False, a name that does not
    resolve at all.

    The one exception is an endpoint the operator put in
    ``OUTBOUND_ALLOW_HOSTS`` (empty by default) — see
    :func:`is_allowlisted_endpoint`. The scheme allowlist still applies to
    it, and so does every other refusal here. It is not resolved, so the
    target it yields has no addresses and is connected by name.

    Under ``INTERNET_ACCESS=never`` (:mod:`domovoi.egress`) a host that is
    not on this network is refused first, with
    ``egress.TURNED_OFF_REASON`` and no DNS lookup — an allowlisted PUBLIC
    name included (the allowlist can't punch through the answer). With
    ``require_resolution=False`` (a store, not a fetch) such a host is
    judged as written and allowed: nothing is resolved.

    The addresses in the target are from this one resolution; a fetcher
    that connects to them (:func:`open_stream`) cannot be sent somewhere
    else by a second, different DNS answer."""
    if not isinstance(url, str) or not url.strip():
        raise UnsafeOutboundURL(str(url), "empty url")
    text = url.strip()
    try:
        parts = urlsplit(text)
    except ValueError:
        raise UnsafeOutboundURL(url, "malformed url") from None
    scheme = (parts.scheme or "").lower()
    if scheme not in ALLOWED_SCHEMES:
        raise UnsafeOutboundURL(url, f"scheme {scheme or '(none)'!r} is not http(s)")
    try:
        host = parts.hostname
        port = parts.port  # raises on a non-numeric / out-of-range port
    except ValueError:
        raise UnsafeOutboundURL(url, "malformed host or port") from None
    if not host:
        raise UnsafeOutboundURL(url, "missing host")
    host = host.rstrip(".").lower()
    effective_port = port if port is not None else _DEFAULT_PORTS[scheme]
    # The internet answer comes first, before anything can resolve the
    # name: under "never" only hosts on this network go on to the rules
    # below (egress.is_local_host never touches DNS).
    from domovoi import egress

    if egress.internet_turned_off() and not egress.is_local_host(host):
        if require_resolution:
            egress._log_refusal(host)
            raise egress.InternetTurnedOff(url)
        # Store-only: the scheme and host checks above have passed, the
        # host is not localhost and not a private literal (it would be
        # local), and nothing may be resolved — so it may be SAVED. The
        # fetch re-checks, and refuses, before a byte moves.
        return OutboundTarget(text, scheme, host, effective_port, ())
    # The operator's own allowlist, consulted on the host AS WRITTEN — a
    # deliberate, server-side "yes, that endpoint" that outranks the
    # address rules below (and only them). Not resolved: connected by name.
    if is_allowlisted_endpoint(host, port, scheme):
        return OutboundTarget(text, scheme, host, effective_port, ())
    if host == "localhost" or host.endswith(".localhost"):
        raise UnsafeOutboundURL(url, "host is localhost")
    addresses = _addresses_for(host)
    if not addresses:
        if require_resolution:
            raise UnsafeOutboundURL(url, f"host {host!r} does not resolve")
        return OutboundTarget(text, scheme, host, effective_port, ())
    if egress.internet_turned_off() and any(is_public_address(ip) for ip in addresses):
        # A local-looking name (one label, .local, .lan) that resolves to a
        # public address is the internet all the same: a resolver that
        # answers unknown names, a search domain, an mDNS answer (R7-MEDIA-7).
        egress._log_refusal(host)
        raise egress.InternetTurnedOff(url)
    for ip in addresses:
        if not is_public_address(ip):
            raise UnsafeOutboundURL(url, f"host {host!r} resolves to a non-public address")
    return OutboundTarget(text, scheme, host, effective_port, tuple(addresses))


async def avet_outbound_url(
    url: str, *, require_resolution: bool = True
) -> OutboundTarget:
    """:func:`vet_outbound_url` off the event loop (resolution blocks)."""
    return await asyncio.to_thread(
        vet_outbound_url, url, require_resolution=require_resolution
    )


def check_outbound_url(url: str, *, require_resolution: bool = True) -> str | None:
    """None when ``url`` may be fetched; otherwise a short reason. The
    rules are :func:`vet_outbound_url`'s — this is the form for a caller
    that only wants the verdict (a store endpoint, a 409 detail)."""
    try:
        vet_outbound_url(url, require_resolution=require_resolution)
    except UnsafeOutboundURL as exc:
        return exc.reason
    return None


def is_safe_outbound_url(url: str, *, require_resolution: bool = True) -> bool:
    """The boolean form of :func:`check_outbound_url`."""
    return check_outbound_url(url, require_resolution=require_resolution) is None


async def acheck_outbound_url(
    url: str, *, require_resolution: bool = True
) -> str | None:
    """:func:`check_outbound_url` off the event loop (resolution blocks)."""
    return await asyncio.to_thread(
        check_outbound_url, url, require_resolution=require_resolution
    )


def require_safe_outbound_url(url: str, *, require_resolution: bool = True) -> None:
    """Raise :class:`UnsafeOutboundURL` unless the check passes
    (``egress.InternetTurnedOff`` when the internet answer refused it)."""
    vet_outbound_url(url, require_resolution=require_resolution)


async def arequire_safe_outbound_url(
    url: str, *, require_resolution: bool = True
) -> None:
    await avet_outbound_url(url, require_resolution=require_resolution)


# ─── Fetchers: connections pinned to the vetted address, redirects ────────
#     re-checked per hop, bodies capped
#
# HOW A CONNECTION IS PINNED. httpx (httpcore underneath) connects to the
# host in the request URL and looks a NAME up itself, at connect time —
# a second resolution the check never saw. So the request that goes out
# carries the vetted address as its URL host: an IP literal is connected
# to as-is (anyio and ``socket.create_connection`` both short-circuit a
# literal; nothing resolves it again). The name is kept where the server
# needs it: the ``Host`` header is exactly what httpx would have sent for
# the URL as written, and over https the request extension
# ``sni_hostname`` (honoured by httpcore ≥ 0.16 on direct and SOCKS
# connections) makes the name the TLS server name — SNI and the name the
# certificate is verified against. The response is then re-attached to
# the request as written, so ``response.url`` (and everything built on
# it: redirect resolution, FetchResult.url, resolve_final_url) names the
# URL, not the address. When a name has several vetted addresses they
# are tried in order; a connection failure moves to the next, a refusal
# (egress's InternetTurnedOffConnectError) does not.
#
# Known residuals, deliberate: an allowlisted endpoint is connected by
# name (the operator named it; the check does not resolve it); within one
# call, two https hops whose names share an address reuse the first hop's
# TLS connection, so the second name's certificate is not checked; each
# hop's address is still vetted (REV-21: the hops share the caller's
# client, whose pool is keyed by the literal address; every fetcher builds
# a client per fetch, so separate fetches never share one); a client routed through an HTTP proxy hands the
# proxy the literal address (the proxy connects, not us — and httpcore's
# CONNECT tunnel does not read ``sni_hostname``, so https through a proxy
# would verify the certificate against the literal and fail; none of the
# fetchers configures a proxy, and a household appliance does not sit
# behind one); cookies keyed on the name are not sent to the literal
# (no fetcher here uses cookies).

# Set on every response :func:`open_stream` opened to a vetted address:
# the literal it connected to (a str). Absent when connected by name.
CONNECTED_ADDRESS_EXTENSION = "domovoi_connected_address"


def _redirect_target(response: Any) -> str | None:
    """The absolute URL a redirect response points at, or None when the
    response is not a redirect."""
    if response.status_code not in _REDIRECT_STATUSES:
        return None
    location = response.headers.get("location")
    if not location:
        raise TooManyRedirects(f"redirect without a Location header: {response.url}")
    return urljoin(str(response.url), location)


def _pinned_request(
    client: Any,
    target: OutboundTarget,
    address: IPAddress,
    method: str,
    headers: dict[str, str] | None,
) -> Any:
    """The request that opens its connection to ``address`` while the
    server sees the URL as written (see HOW A CONNECTION IS PINNED)."""
    import httpx

    logical = httpx.URL(target.url)
    merged = httpx.Headers(headers)
    if "host" not in merged:
        # What httpx sends for the URL as written: host, plus the port
        # when it is not the scheme's default (netloc is punycode for an
        # IDN, bracketed for an IPv6 literal).
        merged["Host"] = logical.netloc.decode("ascii")
    extensions: dict[str, Any] = {}
    if target.scheme == "https":
        extensions["sni_hostname"] = logical.raw_host.decode("ascii")
    return client.build_request(
        method,
        logical.copy_with(host=str(address)),
        headers=merged,
        extensions=extensions,
    )


def _attach_logical(
    client: Any, response: Any, target: OutboundTarget, address: IPAddress,
    method: str, headers: dict[str, str] | None,
) -> Any:
    """Re-attach ``response`` to the request as written, and record the
    address it was opened to."""
    response.request = client.build_request(method, target.url, headers=headers)
    response.extensions[CONNECTED_ADDRESS_EXTENSION] = str(address)
    return response


def _connect_failure_or_raise(exc: BaseException) -> None:
    """A connection error that means "this address did not answer" (try
    the next vetted address) — unless it is a refusal dressed as one:
    egress's ``InternetTurnedOffConnectError`` is an httpx ConnectError
    AND an :class:`OutboundFetchError`, and must propagate at once."""
    if isinstance(exc, OutboundFetchError):
        raise exc


async def _send_pinned(
    client: Any, target: OutboundTarget, method: str, headers: dict[str, str] | None
) -> Any:
    """One hop: send to ``target`` on an ``httpx.AsyncClient`` and return
    the streaming response — connected to one of the vetted addresses
    (tried in order) when the target has any, by name otherwise."""
    import httpx

    if not target.pinned:
        request = client.build_request(method, target.url, headers=headers)
        return await client.send(request, stream=True, follow_redirects=False)
    failure: BaseException | None = None
    for address in target.addresses:
        request = _pinned_request(client, target, address, method, headers)
        try:
            response = await client.send(request, stream=True, follow_redirects=False)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            _connect_failure_or_raise(exc)
            log.debug("outbound: %s did not answer at %s (%s)", target.host, address, exc)
            failure = exc
            continue
        return _attach_logical(client, response, target, address, method, headers)
    assert failure is not None  # the loop ran at least once
    raise failure


def _send_pinned_sync(
    client: Any, target: OutboundTarget, method: str, headers: dict[str, str] | None
) -> Any:
    """Blocking twin of :func:`_send_pinned` for an ``httpx.Client``."""
    import httpx

    if not target.pinned:
        request = client.build_request(method, target.url, headers=headers)
        return client.send(request, stream=True, follow_redirects=False)
    failure: BaseException | None = None
    for address in target.addresses:
        request = _pinned_request(client, target, address, method, headers)
        try:
            response = client.send(request, stream=True, follow_redirects=False)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            _connect_failure_or_raise(exc)
            log.debug("outbound: %s did not answer at %s (%s)", target.host, address, exc)
            failure = exc
            continue
        return _attach_logical(client, response, target, address, method, headers)
    assert failure is not None
    raise failure


def connected_address(response: Any) -> str | None:
    """The literal address a response from :func:`open_stream` /
    :func:`open_stream_sync` was opened to, or None when it was connected
    by name (an allowlisted endpoint) or did not come from them."""
    try:
        value = response.extensions.get(CONNECTED_ADDRESS_EXTENSION)
    except AttributeError:
        return None
    return str(value) if value else None


async def open_stream(
    client: Any,
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    max_redirects: int = MAX_REDIRECTS,
) -> Any:
    """Open ``url`` on an ``httpx.AsyncClient`` and return the streaming
    response, having checked the URL and every redirect target it led
    through, each connection opened to the address its check judged (see
    HOW A CONNECTION IS PINNED above; :func:`connected_address` tells
    which). ``response.url`` is the URL as written, by name. The caller
    owns the response (``await response.aclose()``). Raises
    :class:`UnsafeOutboundURL` / :class:`TooManyRedirects`; network
    errors propagate as httpx raises them."""
    current = url
    for _hop in range(max_redirects + 1):
        target = await avet_outbound_url(current)
        response = await _send_pinned(client, target, method, headers)
        try:
            next_url = _redirect_target(response)
        except TooManyRedirects:
            await response.aclose()
            raise
        if next_url is None:
            return response
        await response.aclose()
        current = next_url
    raise TooManyRedirects(f"more than {max_redirects} redirects: {url}")


def open_stream_sync(
    client: Any,
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    max_redirects: int = MAX_REDIRECTS,
) -> Any:
    """Blocking twin of :func:`open_stream` for an ``httpx.Client``."""
    current = url
    for _hop in range(max_redirects + 1):
        target = vet_outbound_url(current)
        response = _send_pinned_sync(client, target, method, headers)
        try:
            next_url = _redirect_target(response)
        except TooManyRedirects:
            response.close()
            raise
        if next_url is None:
            return response
        response.close()
        current = next_url
    raise TooManyRedirects(f"more than {max_redirects} redirects: {url}")


def _identity_headers(headers: dict[str, str] | None) -> dict[str, str]:
    """The caller's headers with ``Accept-Encoding: identity`` in place of
    whatever they asked for."""
    out = {k: v for k, v in (headers or {}).items() if k.lower() != "accept-encoding"}
    out.update(IDENTITY_ENCODING)
    return out


async def open_raw_stream(
    client: Any,
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    max_redirects: int = MAX_REDIRECTS,
) -> Any:
    """:func:`open_stream` for a body read as it comes, with no total cap
    (a radio station never ends): asks for ``identity`` and refuses an
    answer in any Content-Encoding (closed, then
    :class:`UnsupportedContentEncoding`), so nothing ever inflates it.
    Read it with :func:`iter_raw`; the caller owns the response."""
    response = await open_stream(
        client, url, method=method, headers=_identity_headers(headers),
        max_redirects=max_redirects,
    )
    codings = _content_codings(response)
    if codings:
        await response.aclose()
        raise UnsupportedContentEncoding(str(response.url), ", ".join(codings))
    return response


def open_raw_stream_sync(
    client: Any,
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    max_redirects: int = MAX_REDIRECTS,
) -> Any:
    """Blocking twin of :func:`open_raw_stream` for an ``httpx.Client``;
    read with :func:`iter_raw_sync`."""
    response = open_stream_sync(
        client, url, method=method, headers=_identity_headers(headers),
        max_redirects=max_redirects,
    )
    codings = _content_codings(response)
    if codings:
        response.close()
        raise UnsupportedContentEncoding(str(response.url), ", ".join(codings))
    return response


def _raw_check(response: Any) -> None:
    codings = _content_codings(response)
    if codings:
        raise UnsupportedContentEncoding(str(response.url), ", ".join(codings))


async def iter_raw(response: Any, chunk_size: int = 65536):
    """A response's body as it came over the wire, never decoded (an
    encoded answer is :class:`UnsupportedContentEncoding`). A response
    already read whole (as a mock transport answers; no network does) is
    handed out from its content."""
    _raw_check(response)
    if getattr(response, "is_stream_consumed", False):
        body = response.content
        for i in range(0, len(body), chunk_size):
            yield body[i : i + chunk_size]
        return
    async for chunk in response.aiter_raw(chunk_size):
        yield chunk


def iter_raw_sync(response: Any, chunk_size: int = 65536):
    """Blocking twin of :func:`iter_raw`."""
    _raw_check(response)
    if getattr(response, "is_stream_consumed", False):
        body = response.content
        for i in range(0, len(body), chunk_size):
            yield body[i : i + chunk_size]
        return
    yield from response.iter_raw(chunk_size)


@dataclass(frozen=True)
class FetchResult:
    url: str            # the URL that answered (after any redirects)
    status_code: int
    content: bytes
    content_type: str | None = None
    # ``truncate=True`` only: the body went on past ``max_bytes`` and
    # ``content`` is its first ``max_bytes`` bytes.
    truncated: bool = False
    # The cache validators the answer carried, for a conditional GET next
    # time (If-None-Match / If-Modified-Since).
    etag: str | None = None
    last_modified: str | None = None


def _declared_too_large(response: Any, max_bytes: int) -> bool:
    try:
        declared = int(response.headers.get("content-length", ""))
    except ValueError:
        return False
    return declared > max_bytes


async def fetch_bytes(
    url: str,
    *,
    max_bytes: int,
    timeout: float = 30.0,
    headers: dict[str, str] | None = None,
    client: Any | None = None,
    chunk_size: int = 65536,
    truncate: bool = False,
) -> FetchResult:
    """GET ``url`` through :func:`open_stream` and read at most
    ``max_bytes`` of body. Raises :class:`ResponseTooLarge` the moment the
    cap is exceeded (declared or observed); the caller decides what an
    HTTP error status means. A ``client`` may be supplied (tests pass one
    with a mock transport); otherwise a fresh one is used and closed.

    ``truncate=True`` keeps the first ``max_bytes`` bytes of a longer body
    instead of raising (``FetchResult.truncated`` says so) and stops
    reading there, for a caller that can use a prefix (a feed, newest
    items first). The URL and redirect checks are the same either way.

    The request asks for gzip; ``max_bytes`` counts DECODED bytes, and a
    gzip or deflate body is inflated here a bounded step at a time
    (:class:`_CappedBody`), so a small compressed body that inflates to
    gigabytes stops at the cap without ever being held whole.

    The whole fetch has a deadline, :data:`FETCH_DEADLINE_TIMEOUTS` times
    ``timeout``: past it, ``httpx.ReadTimeout``, as a stalled read gets, or
    with ``truncate=True`` the bytes that have arrived, marked truncated."""
    import httpx

    deadline = time.monotonic() + timeout * FETCH_DEADLINE_TIMEOUTS
    own = client is None
    if own:
        client = httpx.AsyncClient(timeout=timeout)
    try:
        response = await open_stream(client, url, headers=_with_gzip(headers))
        try:
            if not truncate and _declared_too_large(response, max_bytes):
                raise ResponseTooLarge(str(response.url), max_bytes)
            body = _CappedBody(response, max_bytes, truncate)
            # No chunk size: each piece as it arrives, so the deadline is
            # checked per read, not once per 64 KiB (``chunk_size`` is no longer used).
            chunks = response.aiter_raw() if body.raw else _consumed(response)
            async for chunk in chunks:
                if body.add(chunk):
                    break
                if _past_deadline(deadline, timeout, body):
                    break
            content, truncated = body.finish()
        finally:
            await response.aclose()
        return _result(response, content, truncated)
    finally:
        if own:
            await client.aclose()


def fetch_bytes_sync(
    url: str,
    *,
    max_bytes: int,
    timeout: float = 30.0,
    headers: dict[str, str] | None = None,
    client: Any | None = None,
    chunk_size: int = 65536,
    truncate: bool = False,
) -> FetchResult:
    """Blocking twin of :func:`fetch_bytes` (for code already running in a
    worker thread, such as the feedparser callers), ``truncate`` and the
    deadline included."""
    import httpx

    deadline = time.monotonic() + timeout * FETCH_DEADLINE_TIMEOUTS
    own = client is None
    if own:
        client = httpx.Client(timeout=timeout)
    try:
        response = open_stream_sync(client, url, headers=_with_gzip(headers))
        try:
            if not truncate and _declared_too_large(response, max_bytes):
                raise ResponseTooLarge(str(response.url), max_bytes)
            body = _CappedBody(response, max_bytes, truncate)
            chunks = response.iter_raw() if body.raw else [response.content]
            for chunk in chunks:
                if body.add(chunk):
                    # Stop reading: closing the response drops the rest.
                    break
                if _past_deadline(deadline, timeout, body):
                    break
            content, truncated = body.finish()
        finally:
            response.close()
        return _result(response, content, truncated)
    finally:
        if own:
            client.close()


def _past_deadline(deadline: float, timeout: float, body: "_CappedBody") -> bool:
    """True when the whole-fetch deadline has passed and the caller asked for
    ``truncate``: what arrived so far is kept, marked truncated. Without
    ``truncate``, ``httpx.ReadTimeout``."""
    if time.monotonic() > deadline:
        if body.truncate:
            body.truncated = True
            return True
        import httpx

        raise httpx.ReadTimeout(
            f"the answer took over {timeout * FETCH_DEADLINE_TIMEOUTS:g} s to arrive"
        )


async def _consumed(response: Any):
    yield response.content


def _result(response: Any, content: bytes, truncated: bool) -> FetchResult:
    return FetchResult(
        url=str(response.url),
        status_code=response.status_code,
        content=content,
        content_type=response.headers.get("content-type"),
        truncated=truncated,
        etag=response.headers.get("etag"),
        last_modified=response.headers.get("last-modified"),
    )


# The request headers for a body read through :func:`iter_capped`.
IDENTITY_ENCODING = {"Accept-Encoding": "identity"}


def _with_gzip(headers: dict[str, str] | None) -> dict[str, str]:
    """The caller's headers, asking for a gzip/deflate body unless they
    already say what they accept."""
    out = dict(headers or {})
    if not any(k.lower() == "accept-encoding" for k in out):
        out["Accept-Encoding"] = "gzip, deflate"
    return out


class _CappedBody:
    """A response body collected decoded, never more than ``max_bytes`` + 1
    bytes of it in memory.

    The body is always read raw and gzip or deflate is inflated HERE, with
    zlib's ``max_length``: httpx's own decoder inflates a whole network
    chunk at once, and 64 KB of a gzip bomb is ~64 MB decoded. The
    Content-Encoding is read as a list: none, or exactly one of gzip /
    x-gzip / deflate; anything else (two codings, an unknown one) is
    :class:`UnsupportedContentEncoding`, never handed to httpx's decoders.
    Over the cap: :class:`ResponseTooLarge`, or with ``truncate`` the
    first ``max_bytes`` bytes and ``add`` answers True (stop reading)."""

    def __init__(self, response: Any, max_bytes: int, truncate: bool) -> None:
        import zlib

        self.url = str(response.url)
        self.max_bytes = max_bytes
        self.truncate = truncate
        self.buf = bytearray()
        self.truncated = False
        codings = _content_codings(response)
        if len(codings) > 1 or (codings and codings[0] not in ("gzip", "x-gzip", "deflate")):
            raise UnsupportedContentEncoding(self.url, ", ".join(codings))
        encoding = codings[0] if codings else ""
        self._deflate = encoding == "deflate"
        self._started = False
        if encoding in ("gzip", "x-gzip"):
            self._z: Any = zlib.decompressobj(zlib.MAX_WBITS | 16)
        elif self._deflate:
            self._z = zlib.decompressobj()
        else:
            self._z = None
        # Read raw, unless already read whole (a response built from bytes,
        # as a mock transport answers; no network does): httpx decoded it
        # then, under the encoding checked above, and it is taken as is.
        self.raw = not getattr(response, "is_stream_consumed", False)
        if not self.raw:
            self._z = None

    def _take(self, piece: bytes) -> bool:
        self.buf += piece
        if len(self.buf) <= self.max_bytes:
            return False
        if not self.truncate:
            raise ResponseTooLarge(self.url, self.max_bytes)
        del self.buf[self.max_bytes:]
        self.truncated = True
        return True

    def add(self, chunk: bytes) -> bool:
        """Take one chunk; True once the cap is reached (``truncate``)."""
        if self._z is None:
            return self._take(chunk)
        import zlib

        import httpx

        data = chunk
        while data and not self._z.eof:
            room = self.max_bytes + 1 - len(self.buf)
            try:
                piece = self._z.decompress(data, room)
            except zlib.error as exc:
                if self._deflate and not self._started:
                    # "deflate" sent as a raw stream, without the zlib header.
                    self._z = zlib.decompressobj(-zlib.MAX_WBITS)
                    self._started = True
                    continue
                raise httpx.DecodingError(str(exc)) from exc
            self._started = True
            if self._take(piece):
                return True
            data = self._z.unconsumed_tail
        return False

    def finish(self) -> tuple[bytes, bool]:
        if self._z is not None and not self.truncated:
            self._take(self._z.flush(self.max_bytes + 1 - len(self.buf)))
        return bytes(self.buf), self.truncated


async def iter_capped(response: Any, max_bytes: int, chunk_size: int = 65536):
    """Yield a streaming response's body chunks, raising
    :class:`ResponseTooLarge` once more than ``max_bytes`` have passed
    (checked against the declared length first). The body is passed on
    as it came: open the stream with :data:`IDENTITY_ENCODING` as its
    headers; an encoded answer is :class:`UnsupportedContentEncoding`."""
    codings = _content_codings(response)
    if codings:
        raise UnsupportedContentEncoding(str(response.url), ", ".join(codings))
    if _declared_too_large(response, max_bytes):
        raise ResponseTooLarge(str(response.url), max_bytes)
    if getattr(response, "is_stream_consumed", False):
        # Already read in full (a response built from bytes, as in tests);
        # the encoding was checked above, so its content is the raw body.
        body = response.content
        if len(body) > max_bytes:
            raise ResponseTooLarge(str(response.url), max_bytes)
        for i in range(0, len(body), chunk_size):
            yield body[i : i + chunk_size]
        return
    total = 0
    async for chunk in response.aiter_raw(chunk_size):
        total += len(chunk)
        if total > max_bytes:
            raise ResponseTooLarge(str(response.url), max_bytes)
        yield chunk


@dataclass(frozen=True)
class FinalTarget:
    """Where a URL's redirect chain ended, for a caller that hands the
    result to a tool opening its own connection (the radio sampler's
    ffmpeg). ``url`` is the final URL by name; ``address`` the literal
    the final hop was opened to (None when it was connected by name —
    an allowlisted endpoint). A tool given ``url`` resolves the name
    itself, outside this module's guarantee; one given
    :attr:`literal_url` connects where the check looked, but over https
    its certificate check will not match the name unless the tool has
    its own server-name option — the caller's trade-off to make."""

    url: str
    address: str | None

    @property
    def literal_url(self) -> str:
        """``url`` with its host replaced by ``address`` (bracketed for
        IPv6); ``url`` itself when there is no address."""
        if not self.address:
            return self.url
        import httpx

        return str(httpx.URL(self.url).copy_with(host=self.address))


async def resolve_final_target(
    url: str,
    *,
    timeout: float = 10.0,
    headers: dict[str, str] | None = None,
    client: Any | None = None,
) -> FinalTarget:
    """Follow ``url``'s redirects through the check, each hop vetted and
    pinned, and report where the chain ended as a :class:`FinalTarget`.
    Opens and immediately closes the stream; the HTTP status is not
    interpreted."""
    import httpx

    own = client is None
    if own:
        client = httpx.AsyncClient(timeout=httpx.Timeout(timeout, read=timeout))
    try:
        response = await open_stream(client, url, headers=headers)
        try:
            return FinalTarget(url=str(response.url), address=connected_address(response))
        finally:
            await response.aclose()
    finally:
        if own:
            await client.aclose()


async def resolve_final_url(
    url: str,
    *,
    timeout: float = 10.0,
    headers: dict[str, str] | None = None,
    client: Any | None = None,
) -> str:
    """The URL that actually answers for ``url`` after following its
    redirects through the check — for handing to a tool (ffmpeg) that
    would otherwise follow redirects on its own, unchecked. By name: the
    tool will resolve it itself (see :func:`resolve_final_target` for the
    vetted address as well)."""
    final = await resolve_final_target(url, timeout=timeout, headers=headers, client=client)
    return final.url


def describe_blocked(addresses: Iterable[IPAddress]) -> str:
    """Human wording for logs: which of ``addresses`` were refused."""
    return ", ".join(str(ip) for ip in addresses if not is_public_address(ip))


__all__ = [
    "ALLOWED_SCHEMES",
    "CONNECTED_ADDRESS_EXTENSION",
    "MAX_REDIRECTS",
    "AllowEntry",
    "FetchResult",
    "FinalTarget",
    "OutboundFetchError",
    "OutboundTarget",
    "ResponseTooLarge",
    "UnsupportedContentEncoding",
    "TooManyRedirects",
    "UnsafeOutboundURL",
    "acheck_outbound_url",
    "allow_entries",
    "arequire_safe_outbound_url",
    "avet_outbound_url",
    "check_outbound_url",
    "configured_allow_hosts",
    "connected_address",
    "fetch_bytes",
    "fetch_bytes_sync",
    "is_allowlisted_endpoint",
    "is_public_address",
    "is_safe_outbound_url",
    "parse_allow_entries",
    "IDENTITY_ENCODING",
    "iter_capped",
    "open_stream",
    "open_stream_sync",
    "parse_ip_literal",
    "require_safe_outbound_url",
    "resolve_final_target",
    "resolve_final_url",
    "resolve_host",
    "vet_outbound_url",
]
