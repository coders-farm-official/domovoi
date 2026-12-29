"""Transport-level guards shared by the core and the web process.

Everything here runs BEFORE routing and knows nothing about who the
caller is — it is about where the request claims to be going and where it
says it came from, which is the layer the browser's own rules are
enforced at:

* :func:`host_allowed` / :class:`LanHostMiddleware` (CORE-8) — the ``Host``
  header must name this box on the LAN. Without this check a page on the
  public internet can point a name it controls at 127.0.0.1 (DNS
  rebinding) and then read this server from the victim's browser as if it
  were same-origin, because from the browser's point of view it is.
* :func:`origin_allowed` (CORE-2 / CORE-8) — a WebSocket upgrade is exempt
  from the same-origin policy: any page may open one to any host, and
  ``Origin`` is the only thing that says which page did. The LAN regex is
  the one the web process already enforces for CORS, so a page that
  cannot call the REST API cannot open a socket either.
* :class:`BodyLimitMiddleware` (CORE-7) — how much body a route will read
  at all. FastAPI buffers the whole body before validation runs, so
  without a cap here one request decides how much memory the process
  uses, however small the model it was going to be parsed into.

The first two are deliberately generous about what counts as "the LAN",
because the alternative — a household locked out of its own server — is
the failure mode people actually hit.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import re
from typing import Any, Iterable
from urllib.parse import urlsplit

from domovoi.config import settings
from domovoi.untrusted_text import shown

log = logging.getLogger(__name__)

# Suffixes that only resolve on a local network. ``.local`` is mDNS,
# ``.home.arpa`` is the IETF's reserved home-network zone (RFC 8375), and
# ``.lan`` / ``.internal`` are the two every consumer router ships.
LOCAL_SUFFIXES = (".local", ".localhost", ".lan", ".home.arpa", ".internal")

# The origin regex the web process has always used for CORS, kept here so
# the WebSocket check and the CORS policy cannot drift apart.
_LAN_ORIGIN_ALTERNATIVES = (
    r"localhost(:\d+)?",
    r"127\.0\.0\.1(:\d+)?",
    r"\[::1\](:\d+)?",
    r"192\.168\.\d+\.\d+(:\d+)?",
    r"10\.\d+\.\d+\.\d+(:\d+)?",
    r"172\.(1[6-9]|2\d|3[01])\.\d+\.\d+(:\d+)?",
    r"169\.254\.\d+\.\d+(:\d+)?",
    r"[\w-]+\.local(:\d+)?",
    r"[\w-]+\.lan(:\d+)?",
    r"[\w-]+\.home\.arpa(:\d+)?",
    r"[\w-]+\.internal(:\d+)?",
)


def configured_hosts() -> tuple[str, ...]:
    """Extra host names the operator declared in ``TRUSTED_HOSTS``
    (comma-separated). For the household that reaches Domovoi through a
    real name — a reverse proxy, a tailnet, a DNS entry of their own —
    which no rule here could guess."""
    raw = str(getattr(settings, "trusted_hosts", "") or "")
    return tuple(h.strip().lower() for h in raw.split(",") if h.strip())


def _strip_port(host: str) -> str:
    host = host.strip().lower()
    if host.startswith("["):  # [::1]:6370
        end = host.find("]")
        return host[1:end] if end != -1 else host[1:]
    # An IPv6 literal without brackets has several colons; leave it alone.
    if host.count(":") == 1:
        host = host.split(":", 1)[0]
    return host


def _matches_configured(host: str, patterns: Iterable[str]) -> bool:
    for pattern in patterns:
        if pattern.startswith("*."):
            if host == pattern[2:] or host.endswith(pattern[1:]):
                return True
        elif host == pattern:
            return True
    return False


def host_allowed(host: str | None) -> bool:
    """Is ``host`` a name that can only mean this box, on this LAN?

    A missing ``Host`` passes: rebinding needs a NAME, so a request that
    carries none cannot be a rebound one (and HTTP/1.0 health checks send
    none). Otherwise:

    * an IP literal passes when it is private, loopback or link-local —
      never a public address, which is what a rebound name resolves to;
    * a single-label name passes (``localhost``, ``beelink``, the
      container names the harnesses use). A bare label cannot be bought:
      public DNS names always contain a dot, so this cannot be a name an
      attacker controls;
    * a name under a local-only suffix passes;
    * anything the operator named in ``TRUSTED_HOSTS`` passes.
    """
    if not host:
        return True
    host = _strip_port(host)
    if not host:
        return True
    if _matches_configured(host, configured_hosts()):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return bool(
            ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_unspecified
        )
    if "." not in host:
        return True
    return host.endswith(LOCAL_SUFFIXES)


def lan_origin_regex(port: int | None = None) -> str:
    """The CORS / WebSocket origin pattern, including any configured hosts.

    ``port`` pins the pattern to a single port (WEB-8). The web process
    passes its own, because every OTHER service on this machine — a media
    server, a printer's web UI — is a different origin but the same site,
    and an any-port pattern let a page served by one of them read this API
    with the dashboard's cookie attached. The only cross-origin caller that
    legitimately exists is another Domovoi dashboard reached through the
    server switcher, and that one answers on the same port.

    Left as ``None`` the pattern accepts any port, which is what the
    WebSocket ``Origin`` check wants: the dashboard opens the core's
    sockets from the web port, so a socket must never be stricter about
    ports than the REST API beside it.
    """
    suffix = r"(:\d+)?" if port is None else ":" + str(int(port))
    alternatives = [a.replace(r"(:\d+)?", suffix) for a in _LAN_ORIGIN_ALTERNATIVES]
    for name in configured_hosts():
        alternatives.append(re.escape(name.lstrip("*.")) + suffix)
    # \Z, not $: $ also matches before a final newline (CORE-46).
    return r"^https?://(" + r"|".join(alternatives) + r")\Z"


def origin_allowed(origin: str | None) -> bool:
    """May a page at ``origin`` open a socket to us?

    An ABSENT ``Origin`` passes, and has to: the satellites, the Android
    app and every command-line client send none. Only browsers set it,
    and only a browser is subject to the rule this enforces. A present
    ``Origin`` must be a LAN origin — including the literal ``null``,
    which a sandboxed frame sends and which is nobody's LAN.
    """
    if origin is None or not origin.strip():
        return True
    origin = origin.strip()
    try:
        urlsplit(origin)
    except ValueError:      # "http://[": not an address at all
        return False
    if re.match(lan_origin_regex(), origin, flags=re.IGNORECASE):
        return True
    # Fall back to the host predicate for the names the CORS regex does
    # not spell out (a single-label host, a configured wildcard), so the
    # socket is never stricter than the REST API beside it.
    if origin.lower() == "null":
        return False
    host = urlsplit(origin).hostname
    if host is None:
        return False
    return host_allowed(host)


class LanHostMiddleware:
    """Reject an HTTP request whose ``Host`` is not this box on the LAN
    (400), before it reaches a route.

    Pure ASGI rather than Starlette's ``TrustedHostMiddleware`` because
    that one matches literal names and ``*.suffix`` only, and the hosts
    that matter here are whole private IP RANGES plus whatever the
    household's router calls this machine.

    ``websocket`` scopes pass through: a socket is judged on ``Origin``
    (:func:`origin_allowed`) in the route, which is the check that
    actually binds a browser, and closing an upgrade with an HTTP 400 is
    not something a WebSocket client can report usefully.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        host = None
        for key, value in scope.get("headers") or ():
            if key == b"host":
                host = value.decode("latin-1")
                break
        if host_allowed(host):
            await self.app(scope, receive, send)
            return
        # The name is the caller's own words: not in a warning.
        log.warning("refused a request for a Host that is not a LAN name")
        log.info("the refused Host: %s", shown(host))
        body = b"Host header is not a name this server answers to"
        await send({
            "type": "http.response.start",
            "status": 400,
            "headers": [
                (b"content-type", b"text/plain; charset=utf-8"),
                (b"content-length", str(len(body)).encode()),
            ],
        })
        await send({"type": "http.response.body", "body": body})


# ─── Request-body limits (CORE-7) ─────────────────────────────────────────

# A JSON request to this household is a sentence someone said, a room
# name, a handful of config keys. One mebibyte is already generous for
# all of it, and the point of a cap is that the body is refused rather
# than buffered: `await request.body()` reads the whole thing into memory
# before validation ever runs, so without this a single request decides
# how much RAM the process uses.
DEFAULT_MAX_BODY_BYTES = 1024 * 1024

MB = 1024 * 1024

#: The largest plugin zip the house accepts (installer.MAX_ZIP_BYTES is
#: this number), and the request that carries it: the zip plus its form.
#: Install and upgrade take both from here, at every hop (core guard, web
#: guard, web upload middleware, web proxy), so a zip that can be installed
#: can be upgraded.
PLUGIN_ZIP_MAX_BYTES = 100 * MB
PLUGIN_UPLOAD_BODY_BYTES = PLUGIN_ZIP_MAX_BYTES + MB
PLUGIN_TOO_LARGE = f"That plugin file is too large: plugin zips can be up to {PLUGIN_ZIP_MAX_BYTES // MB} MB."

#: The upgrade route has the plugin's slug (manifest.py SLUG_RE) in its
#: middle, so no prefix can name it. Matched whole, never as a prefix: a
#: plugin's own routes under /api/plugins/<slug>/... keep the default.
PLUGIN_UPGRADE_PATH = re.compile(r"/(?:v1|api)/plugins/[a-z][a-z0-9_]{1,31}/upgrade")

#: A phone's shared calendars (web/backend/api/calendar.py). 8 MB is what the
#: phones hold themselves to (both send at most 9/10 of it).
CALENDAR_SHARE_PATH = re.compile(r"/api/calendar/phones/[^/]+")
CALENDAR_SHARE_BODY_BYTES = 8 * MB

#: One method on one route, matched whole (the pattern must cover the entire
#: path).
ROUTE_UPLOAD_LIMITS: tuple[tuple[str, re.Pattern[str], int], ...] = (
    ("POST", PLUGIN_UPGRADE_PATH, PLUGIN_UPLOAD_BODY_BYTES),
    ("PUT", CALENDAR_SHARE_PATH, CALENDAR_SHARE_BODY_BYTES),
    # A phone's private long-document job: a document, as
    # /api/chat/documents (chat_documents.py caps the file at 100 MB).
    # Only the upload: the job's own routes under it are small.
    ("POST", re.compile(r"/api/chat/doc-jobs"), 101 * MB),
)

# The routes that legitimately carry a big body, longest-prefix first.
# Each one already enforces its own domain limit further in (a member
# cap on a zip, a byte cap on a model); these are the transport-level
# ceilings that stop a body nobody asked for from being read at all.
UPLOAD_LIMITS: tuple[tuple[str, int], ...] = (
    # A music library zip, and the file manager's bulk import.
    ("/api/music/library/upload", 8 * 1024 * 1024 * 1024),
    ("/api/files/upload", 8 * 1024 * 1024 * 1024),
    # One file of a folder upload, streamed to disk as it arrives (the
    # route's own cap, files.py MAX_UPLOAD_FILE_BYTES, is the same 8 GiB).
    ("/api/files/upload-stream", 8 * 1024 * 1024 * 1024),
    ("/api/files/import", 8 * 1024 * 1024 * 1024),
    # A Piper voice: the .onnx plus its .onnx.json (voices.py caps the
    # model itself at 200 MB).
    ("/api/voices/piper", 512 * 1024 * 1024),
    # Documents and the chat surface.
    ("/api/documents/upload", 512 * 1024 * 1024),
    ("/api/documents/drawings/write", 64 * 1024 * 1024),
    ("/api/documents/text", 64 * 1024 * 1024),
    ("/api/documents/sheet", 64 * 1024 * 1024),
    # The document editor's saves and conversions: a formatted document
    # with its pictures embedded (documents.py _DOC_MAX_BYTES, 32 MiB),
    # as a JSON string, plus its markdown twin.
    ("/api/documents/doc", 48 * 1024 * 1024),
    ("/api/documents/doc-save-as", 48 * 1024 * 1024),
    ("/api/documents/convert", 48 * 1024 * 1024),
    # The Univer sheet editor's whole workbook: at most 250,000 cells in all
    # (sheet_workbook.MAX_SAVE_CELLS), about 25 MB of JSON with room for text.
    ("/api/documents/workbook", 32 * 1024 * 1024),
    ("/api/chat/uploads", 64 * 1024 * 1024),
    # A document for a chat, and one a phone hands over to be read
    # (chat_documents.py caps the file itself at 100 MB, as it streams).
    ("/api/chat/documents", 101 * 1024 * 1024),
    # A video for a chat: the body is the file, streamed to disk as it
    # arrives (domovoi/chat_video/limits.py caps it at 2 GiB, as it streams).
    ("/api/chat/videos", 2 * 1024 * 1024 * 1024 + 64 * 1024),
    # A phone chat's letter photo for the home server to read (D6): 8 MB
    # (web/backend/api/chat_letters.py MAX_PHOTO_BYTES) plus its form; the
    # handler reads it into memory, never spooled.
    ("/api/chat/letters/read", 8 * 1024 * 1024 + 64 * 1024),
    # A plugin zip, on both the core route and the web proxy in front of it.
    ("/v1/plugins/install", PLUGIN_UPLOAD_BODY_BYTES),
    ("/api/plugins/install", PLUGIN_UPLOAD_BODY_BYTES),
    # One release APK an admin hands the server (domovoi/android_app.py
    # caps an APK at 200 MiB; the route at the release's largest file).
    ("/v1/admin/android-app/upload", 210 * 1024 * 1024),
    ("/api/satellites/android-app/upload", 210 * 1024 * 1024),
    # A document on its way to a printer: the web door reads the file
    # (at most 100 MB, web/backend/api/printers.py) and posts it here.
    ("/v1/print/preview", 101 * 1024 * 1024),
    ("/v1/print/jobs", 101 * 1024 * 1024),
    # An update from an offline kit (domovoi/kit_update.py): kit.json (at
    # most 64 MiB, offline_kit/format.py MAX_KIT_JSON), then each file in
    # chunks of at most 16 MiB (CHUNK_MAX), on the core and the web door.
    ("/v1/admin/offline-kit/update", 65 * 1024 * 1024),
    ("/api/offline-kit/update", 65 * 1024 * 1024),
    # Phone backup chunks: at most 16 MiB each
    # (web/backend/api/phone_backup.py CHUNK_MAX).
    ("/api/phone-backup/uploads", 16 * 1024 * 1024 + 64 * 1024),
    # A wake word zip (domovoi/wake_import.py MAX_ZIP_BYTES), both hops.
    ("/v1/admin/wake/import", 6 * 1024 * 1024),
    ("/api/wake-words/import", 6 * 1024 * 1024),
)


def default_body_limit() -> int:
    try:
        return max(1024, int(getattr(settings, "max_request_bytes", 0) or 0)
                   or DEFAULT_MAX_BODY_BYTES)
    except (TypeError, ValueError):  # pragma: no cover — malformed .env
        return DEFAULT_MAX_BODY_BYTES


def body_limit_for(path: str, method: str = "POST") -> int:
    """The largest body ``method path`` may carry, in bytes."""
    for route_method, pattern, limit in ROUTE_UPLOAD_LIMITS:
        if method == route_method and pattern.fullmatch(path):
            return limit
    best: int | None = None
    best_len = -1
    for prefix, limit in UPLOAD_LIMITS:
        if (path == prefix or path.startswith(prefix + "/")) and len(prefix) > best_len:
            best, best_len = limit, len(prefix)
    return best if best is not None else default_body_limit()


#: Routes whose clients read a coded JSON refusal ({"detail", "code",
#: "max_mb"}) rather than the plain line: the phone words it.
JSON_413 = {
    "/api/chat/letters/read": "That photo is too large: the home server reads photos of up to 8 MB.",
}


def is_plugin_upload(path: str) -> bool:
    """Whether ``path`` takes a plugin zip (install or upgrade)."""
    return bool(PLUGIN_UPGRADE_PATH.fullmatch(path)) or any(
        path == p or path.startswith(p + "/") for p in ("/v1/plugins/install", "/api/plugins/install"))


def coded_413(path: str, limit: int) -> dict[str, Any] | None:
    """The JSON refusal for a route whose caller words it, else None."""
    if is_plugin_upload(path):
        return {"detail": PLUGIN_TOO_LARGE, "code": "zip_too_large", "max_mb": PLUGIN_ZIP_MAX_BYTES // MB}
    detail = JSON_413.get(path)
    if detail is None:
        return None
    return {"detail": detail, "code": "file_too_large", "max_mb": limit // MB}


async def _send_413(send: Any, limit: int, path: str = "") -> None:
    coded = coded_413(path, limit)
    if coded is not None:
        body = json.dumps(coded).encode()
        kind = b"application/json"
    else:
        body = f"request body exceeds the {limit}-byte limit for this route".encode()
        kind = b"text/plain; charset=utf-8"
    await send({
        "type": "http.response.start",
        "status": 413,
        "headers": [
            (b"content-type", kind),
            (b"content-length", str(len(body)).encode()),
        ],
    })
    await send({"type": "http.response.body", "body": body})


def _note_oversized(scope: dict, limit: int) -> None:
    """Said before anything knows who asked: the warning carries none of the
    caller's words, so it stays one line however often it happens."""
    log.warning("refused a request whose body is over the size limit")
    log.info("over the %d-byte limit: %s %s", limit,
             shown(scope.get("method"), 10), shown(scope.get("path"), 160))


class BodyLimitMiddleware:
    """Refuse a request body over the route's limit with ``413``.

    Two paths, because a client can decline to say how much it is about
    to send:

    * a ``Content-Length`` over the limit is refused BEFORE the
      application is called, so the body is never read;
    * otherwise the body is counted as it streams and the request is cut
      off the moment it crosses the limit. Everything the application
      sends afterwards is dropped, so a handler that was mid-response
      cannot emit a second one.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        limit = body_limit_for(scope.get("path", "") or "", scope.get("method", ""))
        declared = None
        for key, value in scope.get("headers") or ():
            if key == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    declared = None
                break

        if declared is not None and declared > limit:
            _note_oversized(scope, limit)
            await _send_413(send, limit, scope.get("path", "") or "")
            return

        read = 0
        responded = False

        async def limited_receive() -> dict:
            nonlocal read, responded
            message = await receive()
            if message.get("type") == "http.request":
                read += len(message.get("body") or b"")
                if read > limit:
                    _note_oversized(scope, limit)
                    responded = True
                    await _send_413(send, limit, scope.get("path", "") or "")
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message: dict) -> None:
            if responded:
                return
            await send(message)

        await self.app(scope, limited_receive, guarded_send)


async def read_multipart(request, **limits):
    """``request.form(**limits)``, with a body that isn't a readable
    multipart form answered 400 (what FastAPI's own form parsing said).
    For routes that parse their form after their gate rather than through
    Form()/File() parameters, which FastAPI reads before any dependency
    runs. Anything else (a body-size refusal from the transport guard's
    middleware) passes through untouched."""
    from fastapi import HTTPException
    from starlette.formparsers import MultiPartException

    try:
        return await request.form(**limits)
    except MultiPartException as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    except Exception as e:  # noqa: BLE001 — python-multipart's own parse errors
        if type(e).__module__.split(".")[0] in ("python_multipart", "multipart"):
            raise HTTPException(status_code=400, detail="the upload is not a readable multipart form") from None
        raise
