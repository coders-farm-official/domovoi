"""The ONE egress choke point: may this box use the internet at all?

The household answers one question, ``INTERNET_ACCESS`` (Settings →
Internet, the Windows installer, ``env_bootstrap --internet``):

* ``always``    — yes, it's on our home internet;
* ``sometimes`` — the connection comes and goes, or it's slow or metered;
* ``never``     — no; keep everything in the house;
* unset (``""``) — nobody has answered: exactly today's behaviour.

``always`` and ``sometimes`` only change DEFAULTS (``domovoi/config.py``
``PROFILE_DEFAULTS``). ``never`` is also a gate, and this module is it:

* :func:`check_destination` / :func:`require_destination` — a URL whose
  host is not on this network is refused under ``never``. "Not on this
  network" is decided from the host AS WRITTEN, with no DNS at all (a
  lookup is egress too): loopback, private, link-local, CGNAT and ULA
  literals, ``localhost``, single-label names and the LAN suffixes below
  stay reachable — satellites, the router, Ollama, Postgres, MPD, a LAN
  feed mirror. "never" means no internet, not no network.
* :func:`require_internet` — egress that has no URL (AcoustID,
  Shazam, ``git fetch``, ``pip``, ``docker pull``) and LOCAL
  services that proxy to the internet (SearXNG, an Ollama registry pull).
* :func:`async_client` / :func:`sync_client` and the request hooks — an
  ``httpx`` client that refuses non-local URLs, redirect hops included.
* :func:`http_exception` — the one refusal shape for HTTP routes: 409,
  ``detail`` = :data:`TURNED_OFF_REASON`, header
  ``X-Domovoi-Refusal: internet-off``.

:mod:`domovoi.net_safety` consults this module, so every caller of the
outbound-URL check (news and podcast feeds, ICY, the radio stream proxy,
the Ollama registry check, plugins through ``sdk.net_safety`` /
``webkit.net_safety``) refuses under ``never`` with no code of its own.
The SDK's ``HttpFactory`` and the web plugin host's ``http()`` install
:func:`async_request_hook`, so plugin clients refuse too.

Where the answer comes from — :func:`policy`, in BOTH processes: the
process environment first (``INTERNET_ACCESS``, any case, exactly as
pydantic-settings reads it), then ``domovoi/.env``. The web process has
no live copy of the core's settings, so a shared read of ``.env`` (cached
on its mtime) is the one source both agree on right after a dashboard
save. Nothing else parses ``INTERNET_ACCESS``.

Importable by the web process and by plugin web modules (re-exported as
``webkit.egress`` and ``sdk.egress``): stdlib + :mod:`domovoi.net_safety`
+ :mod:`domovoi.config_env_writer` at import time; ``httpx``, ``fastapi``
and ``dotenv`` only inside the functions that need them. It must never
import :mod:`domovoi.config` (config imports this module).

CLI::

    python -m domovoi.egress --print-policy    # the answer, or an empty line
    python -m domovoi.egress --check URL       # "allowed" or the reason
"""

from __future__ import annotations

import argparse
import contextlib
import logging
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator, Mapping
from urllib.parse import urlsplit

from domovoi import config_env_writer, net_safety, off_answers, off_switches, settings_file

if TYPE_CHECKING:  # pragma: no cover
    import fastapi
    import httpx

log = logging.getLogger(__name__)

POLICIES: tuple[str, ...] = ("always", "sometimes", "never")

# The one sentence every refusal carries — HTTP detail, exception text,
# dashboard toast (web/static/components.jsx INTERNET_OFF_MESSAGE is the
# same string; a test keeps them equal).
TURNED_OFF_REASON: str = "internet access is turned off for this box (Settings → Privacy → Internet)"

# Name suffixes that mean "a machine on this network". Keep in step with
# domovoi/transport_guard.LOCAL_SUFFIXES (a test asserts the overlap).
LOCAL_NAME_SUFFIXES: tuple[str, ...] = (
    ".local", ".localhost", ".lan", ".home.arpa", ".internal", ".localdomain",
)

ENV_KEY = "INTERNET_ACCESS"
_HELD_KEY = "internet_access"
REFUSAL_HEADER = "X-Domovoi-Refusal"
REFUSAL_VALUE = "internet-off"

# Spellings a person plausibly means. Matched case- and
# whitespace-insensitively; anything else reads as unanswered (D4).
_ALIASES: dict[str, str] = {
    **{k: "always" for k in ("always", "yes", "true", "on", "online", "enabled")},
    **{k: "sometimes" for k in ("sometimes", "limited", "metered", "intermittent")},
    **{k: "never" for k in (
        "never", "no", "false", "off", "offline", "none", "disabled", "dark",
    )},
    **{k: "" for k in ("", "unset", "ask")},
}

_warned_unknown: set[str] = set()
_refused_whats: set[str] = set()
# override_policy stack: innermost last; None = "no override at this level".
_overrides: list[str | None] = []
# policy() cache: (key, value). The key is what can change the answer.
_cache: tuple[tuple[Any, ...], str] | None = None


class InternetTurnedOff(net_safety.UnsafeOutboundURL):
    """Raised when the answer is ``never`` and something tries to reach
    the internet. Subclasses :class:`net_safety.UnsafeOutboundURL` (a
    ``ValueError``), so every existing ``except UnsafeOutboundURL /
    OutboundFetchError / ValueError`` still refuses rather than crashing.
    The price is the durable-failure rule: background work must never
    record this as "that URL is bad" — it is a setting, not a verdict."""

    def __init__(self, what: str) -> None:
        super().__init__(what, TURNED_OFF_REASON)
        self.what = what


# ─── The answer ───────────────────────────────────────────────────────────


def normalize_policy(value: object) -> str:
    """``""`` / ``"always"`` / ``"sometimes"`` / ``"never"`` for a raw
    value. ``None`` and blank are unanswered; a bool reads as its word.
    An unknown value is unanswered too, with ONE warning per distinct
    value (neither always nor never is a safe guess for a typo)."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "always" if value else "never"
    text = str(value).strip().lower()
    if text in _ALIASES:
        return _ALIASES[text]
    if text not in _warned_unknown:
        _warned_unknown.add(text)
        log.warning(
            "INTERNET_ACCESS=%r is not one of always, sometimes, never — "
            "treating it as not answered (today's behaviour)", value,
        )
    return ""


def _environ_value(environ: Mapping[str, str]) -> str | None:
    """The raw ``INTERNET_ACCESS`` from ``environ``, matched
    case-insensitively (pydantic-settings' default), or None when absent.
    An empty value counts as present: it shadows ``.env``, as it does for
    pydantic-settings."""
    value = environ.get(ENV_KEY)
    if value is not None:
        return value
    for key, val in environ.items():
        if key.upper() == ENV_KEY:
            return val
    return None


def _env_file_value(path: Path) -> str | None:
    """The raw value of an uncommented ``INTERNET_ACCESS=`` line in the
    ``.env`` at ``path``, or None (no file, no line). One that can't be read
    keeps the last value read; with none it is ``never``
    (domovoi/settings_file.py)."""
    state, raw = settings_file.value(path, ENV_KEY)
    return "never" if state == settings_file.NEVER else raw


def read_policy(
    env_path: Path | None = None, environ: Mapping[str, str] | None = None
) -> str:
    """The answer as the next boot will read it, uncached: ``environ``
    (default ``os.environ``) first, then the ``.env`` file (default
    ``domovoi/.env``; commented lines don't count), then ``""``."""
    env = os.environ if environ is None else environ
    raw = _environ_value(env)
    if raw is not None:
        return normalize_policy(raw)
    path = Path(env_path) if env_path is not None else config_env_writer._ENV_FILE
    return normalize_policy(_env_file_value(path))


def policy() -> str:
    """The live answer. An :func:`override_policy` wins (tests, harness);
    otherwise :func:`read_policy`, cached on the environment value and the
    ``.env`` file's path, mtime and size — one ``os.stat`` per call, so
    every egress check can afford it, and a dashboard save (which rewrites
    ``.env``) is seen by both processes on their next check."""
    global _cache
    for value in reversed(_overrides):
        if value is not None:
            return value
    # "No" that .env couldn't take, held for this run (off_switches).
    if off_switches.held(_HELD_KEY) == "never":
        return "never"
    raw = _environ_value(os.environ)
    path = config_env_writer._ENV_FILE
    stamp: tuple[int, int] | None
    try:
        st = os.stat(path)
        stamp = (st.st_mtime_ns, st.st_size)
    except OSError:
        stamp = None
    key = (raw, str(path), stamp)
    cached = _cache
    if cached is not None and cached[0] == key:
        return cached[1]
    if raw is not None:
        value = normalize_policy(raw)
    else:
        value = normalize_policy(_env_file_value(Path(path)))
        if settings_file.failing(Path(path), ENV_KEY):
            return value  # a failed read is tried again at the next call
    _cache = (key, value)
    return value


def stated_policy() -> str:
    """The answer to SHOW: what the house chose, even while this process
    holds back what it gates (not heard from the core yet)."""
    if not off_switches.unreached():
        return policy()
    if off_switches.chosen(_HELD_KEY) == "never":
        return "never"
    return read_policy()


def internet_allowed() -> bool:
    """False only under ``never``. Unanswered, always and sometimes all
    allow (sometimes only changes defaults)."""
    return policy() != "never"


def internet_turned_off() -> bool:
    return policy() == "never"


@contextlib.contextmanager
def override_policy(value: str | None) -> Iterator[None]:
    """Pin the answer for a block (tests and the egress harness).
    Nestable; the innermost wins. ``None`` adds no override at this
    level. The value goes through :func:`normalize_policy`. The exit
    pops the list it pushed to, even if a test swapped the module's list
    meanwhile."""
    stack = _overrides
    stack.append(None if value is None else normalize_policy(value))
    try:
        yield
    finally:
        stack.pop()


# ─── Where a URL goes ─────────────────────────────────────────────────────


def is_local_host(host: str) -> bool:
    """Whether ``host`` (as written in a URL) names a machine on this
    network. NEVER resolves a name.

    * An IP literal, in any spelling :func:`net_safety.parse_ip_literal`
      accepts (``127.1``, ``0x7f000001``): local when it is not a public
      address — loopback, RFC 1918, link-local, CGNAT, ULA…
    * A name: ``localhost``, ``host.docker.internal``, anything ending in
      :data:`LOCAL_NAME_SUFFIXES`, and any single-label name (``nas``).
    * Anything else — a dotted public name — is not local."""
    if not isinstance(host, str):
        return False
    h = host.strip().lower()
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    if h.endswith("."):
        h = h[:-1]
    # A resolver may read a look-alike (an ideographic or full-width dot, a
    # full-width letter) as something else than what stands here.
    if not h or not h.isascii():
        return False
    literal = net_safety.parse_ip_literal(h)
    if literal is not None:
        return not net_safety.is_public_address(literal)
    if h in ("localhost", "host.docker.internal"):
        return True
    if any(h.endswith(suffix) for suffix in LOCAL_NAME_SUFFIXES):
        return True
    return "." not in h


def _log_refusal(what: str) -> None:
    """INFO the first time each ``what`` is refused in this process, then
    DEBUG — a polling worker must not flood the journal."""
    label = str(what)[:200]
    if label not in _refused_whats:
        _refused_whats.add(label)
        log.info("internet off: refused %s", label)
    else:
        log.debug("internet off: refused %s", label)


def log_refusal(what: str) -> None:
    """Log a refusal the caller made itself (it checked
    :func:`check_destination` and answered without raising): INFO the
    first time per ``what`` in this process, DEBUG after that."""
    _log_refusal(what)


def check_destination(url: str) -> str | None:
    """None when ``url`` may be fetched as far as the internet answer is
    concerned; :data:`TURNED_OFF_REASON` when the answer is ``never`` and
    the URL's host is not :func:`is_local_host`. A URL with no parseable
    host is not this module's business (None) — ``net_safety`` or httpx
    refuses it on its own terms. Never resolves a name."""
    if not internet_turned_off():
        return None
    try:
        host = urlsplit(str(url).strip()).hostname
    except ValueError:
        return None
    if not host:
        return None
    if is_local_host(host):
        return None
    return off_switches.UNREACHED_REASON if off_switches.unreached() else TURNED_OFF_REASON


def require_destination(url: str) -> None:
    """Raise :class:`InternetTurnedOff` when :func:`check_destination`
    refuses ``url``."""
    if check_destination(url) is not None:
        try:
            host = urlsplit(str(url).strip()).hostname or str(url)
        except ValueError:
            host = str(url)
        _log_refusal(host)
        raise InternetTurnedOff(str(url))


def require_internet(what: str) -> None:
    """Raise :class:`InternetTurnedOff` under ``never``. For egress with
    no URL and for local services that proxy to the internet. ``what`` is
    a short human label: "web search", "song identification"."""
    if internet_turned_off():
        _log_refusal(what)
        raise InternetTurnedOff(what)


# ─── httpx ────────────────────────────────────────────────────────────────


_CONNECT_ERROR_CLASS: type | None = None


def _connect_error_class() -> type:
    """:class:`InternetTurnedOffConnectError`, built on first use so this
    module never imports httpx at import time."""
    global _CONNECT_ERROR_CLASS
    if _CONNECT_ERROR_CLASS is None:
        import httpx

        class InternetTurnedOffConnectError(InternetTurnedOff, httpx.ConnectError):
            """What an egress-hooked httpx client raises under ``never``.

            Both an :class:`InternetTurnedOff` (so ``except
            InternetTurnedOff`` / ``UnsafeOutboundURL`` / ``ValueError``
            still refuse) and an ``httpx.ConnectError`` (so a plugin that
            only handles ``httpx.HTTPError`` / ``httpx.TransportError``
            treats it as the network being unavailable, which it is,
            instead of letting a ValueError surface as a 500)."""

            def __init__(self, what: str, request: Any = None) -> None:
                InternetTurnedOff.__init__(self, what)
                # httpx.HTTPError.__init__ is not on this MRO path; its
                # ``request`` property reads ``_request``.
                self._request = request

        InternetTurnedOffConnectError.__module__ = __name__
        _CONNECT_ERROR_CLASS = InternetTurnedOffConnectError
    return _CONNECT_ERROR_CLASS


def __getattr__(name: str) -> Any:
    # ``egress.InternetTurnedOffConnectError`` without importing httpx at
    # module import (PEP 562).
    if name == "InternetTurnedOffConnectError":
        return _connect_error_class()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _refuse_request(request: Any) -> None:
    # This hook judges; it never connects — the connection is httpx's,
    # and for a request :func:`net_safety.open_stream` pinned, the URL
    # host IS the vetted literal address (the name rides in the Host
    # header). So under ``never`` the hook judges the address the socket
    # opens to: a name that merely looks local (``media.lan``) but
    # resolves to the internet is refused here, which is what "never"
    # means. Nothing in this module resolves a name or connects by one.
    url = str(request.url)
    if check_destination(url) is not None:
        try:
            host = urlsplit(url).hostname or url
        except ValueError:
            host = url
        _log_refusal(host)
        raise _connect_error_class()(url, request=request)


async def async_request_hook(request: Any) -> None:
    """httpx request event hook (async client): runs for every request a
    client sends, redirect hops included. Under ``never`` a non-local URL
    raises :class:`InternetTurnedOffConnectError` — an
    :class:`InternetTurnedOff` that is also an ``httpx.ConnectError``."""
    _refuse_request(request)


def sync_request_hook(request: Any) -> None:
    """httpx request event hook (sync client); see :func:`async_request_hook`."""
    _refuse_request(request)


def _with_hook(kwargs: dict[str, Any], hook: Any) -> dict[str, Any]:
    hooks = dict(kwargs.pop("event_hooks", None) or {})
    request_hooks = [h for h in list(hooks.get("request") or []) if h is not hook]
    hooks["request"] = [hook, *request_hooks]
    kwargs["event_hooks"] = hooks
    return kwargs


def async_client(*, client_class: Any = None, **kwargs: Any) -> "httpx.AsyncClient":
    """An ``httpx.AsyncClient`` (or ``client_class``, a subclass) that
    refuses non-local URLs under ``never``: :func:`async_request_hook` runs
    FIRST; the caller's own request hooks are kept after it."""
    import httpx

    return (client_class or httpx.AsyncClient)(**_with_hook(kwargs, async_request_hook))


def sync_client(**kwargs: Any) -> "httpx.Client":
    """Blocking twin of :func:`async_client`."""
    import httpx

    return httpx.Client(**_with_hook(kwargs, sync_request_hook))


# ─── How a refusal looks ──────────────────────────────────────────────────


def http_exception(what: str | None = None) -> "fastapi.HTTPException":
    """The refusal for an HTTP route that would reach the internet: 409,
    ``detail`` = :data:`TURNED_OFF_REASON`, ``X-Domovoi-Refusal:
    internet-off``. The caller raises it."""
    from fastapi import HTTPException

    if off_switches.unreached():  # not the house's choice: don't say it is
        return HTTPException(status_code=503, detail=off_switches.UNREACHED_REASON)
    if what:
        _log_refusal(what)
    return HTTPException(
        status_code=409,
        detail=TURNED_OFF_REASON,
        headers={REFUSAL_HEADER: REFUSAL_VALUE},
    )


def spoken_offline_phrase() -> str:
    """The start of a spoken "can't reach the internet" reply. The caller
    finishes the sentence ("…, so I can't check that.")."""
    if internet_turned_off():
        return "I'm set to stay off the internet"
    return "I don't have internet right now"


def spoken_offline_reply(cant: str, *, admin: bool = False) -> str:
    """The whole spoken "no internet" reply: "<phrase>, so I can't
    <cant>." and, when the household set the internet answer to never,
    who can change that and where (owner, Q2: domovoi/off_answers.py);
    the steps themselves when ``admin`` (the turn's
    ``Context.proven_admin``). A dropped connection gets no such line:
    nothing was switched off."""
    line = f"{spoken_offline_phrase()}, so I can't {cant}."
    if internet_turned_off():
        line = off_answers.with_turn_on(line, off_answers.INTERNET, admin=admin)
    return line


def describe_policy() -> str:
    """The answer and where it came from, for the boot log: "never (from
    the INTERNET_ACCESS environment variable)", "always (from
    domovoi/.env)", "unanswered (no INTERNET_ACCESS set)". An override
    (tests, harness) says so."""
    for value in reversed(_overrides):
        if value is not None:
            return f"{value or 'unanswered'} (pinned by an override)"
    raw = _environ_value(os.environ)
    if raw is not None:
        value = normalize_policy(raw) or "unanswered"
        shown = "empty" if not raw.strip() else repr(raw)
        return f"{value} (from the INTERNET_ACCESS environment variable, {shown}; it shadows domovoi/.env)"
    path = Path(config_env_writer._ENV_FILE)
    raw = _env_file_value(path)
    if raw is None:
        return f"unanswered (no INTERNET_ACCESS in the environment or in {path})"
    return f"{normalize_policy(raw) or 'unanswered'} (from {path})"


def apply_process_env() -> bool:
    """Under ``never``, set ``HF_HUB_OFFLINE=1`` for this process when it
    is absent or empty, so ``huggingface_hub`` (read at its import) never
    asks huggingface.co. A non-empty value set by hand wins, even "0".
    Returns True when it set the variable."""
    if not internet_turned_off():
        return False
    if os.environ.get("HF_HUB_OFFLINE"):
        return False
    os.environ["HF_HUB_OFFLINE"] = "1"
    log.info("internet off: HF_HUB_OFFLINE=1 for this process")
    return True


# ─── CLI ──────────────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m domovoi.egress",
        description="The internet-access answer (INTERNET_ACCESS) and its gate.",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--print-policy", action="store_true",
        help="print the answer (always, sometimes, never; an empty line when unanswered)",
    )
    group.add_argument(
        "--check", metavar="URL",
        help="print 'allowed' or the reason the URL is refused; exit 1 when refused",
    )
    args = parser.parse_args(argv)
    if args.print_policy:
        # The update unit asks this way: a "no" not yet saved counts.
        print("never" if off_switches.recorded().get(_HELD_KEY) == "never" else policy())
        return 0
    reason = check_destination(args.check)
    if reason is None:
        print("allowed")
        return 0
    print(reason)
    return 1


__all__ = [
    "ENV_KEY",
    "InternetTurnedOff",
    "LOCAL_NAME_SUFFIXES",
    "POLICIES",
    "REFUSAL_HEADER",
    "REFUSAL_VALUE",
    "TURNED_OFF_REASON",
    "apply_process_env",
    "async_client",
    "async_request_hook",
    "check_destination",
    "http_exception",
    "internet_allowed",
    "internet_turned_off",
    "is_local_host",
    "log_refusal",
    "normalize_policy",
    "override_policy",
    "policy",
    "read_policy",
    "require_destination",
    "require_internet",
    "spoken_offline_phrase",
    "sync_client",
    "sync_request_hook",
]


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
