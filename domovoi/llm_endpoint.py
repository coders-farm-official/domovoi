"""Which model server answers: this house's Ollama (the default), or a
server that speaks the OpenAI API (vLLM, llama.cpp, LM Studio, LocalAI, a
hosted service).

The choice lives in ``domovoi/.env`` (``LLM_KIND`` and friends), read live
by BOTH processes the way :mod:`domovoi.ai_features` reads its switch: the
process environment first, then the file (cached on its mtime and size). So
nothing takes effect that wasn't saved first, and the dashboard process
sees a change without a restart. It is written only by :func:`save` (an
admin, ``/v1/admin/llm-endpoint``), never by the general settings save.

The rules for where the household's words may go (:func:`check`), applied
every time the server is called, not only when it is saved:

* ``http`` or ``https`` only, no name and password in the address;
* with internet access answered No, only this computer or the home network:
  the address as written must look local (:func:`domovoi.egress.is_local_host`,
  so a dotted public-style name is refused with no lookup at all) AND every
  address it resolves to must be loopback or private;
* plain ``http`` to anything on the internet only after an admin confirmed
  that exact address;
* a name is connected to by the address that was checked, so it can't
  answer with another one a moment later.

"On the internet" means a resolved address is public
(:func:`domovoi.net_safety.is_public_address`); "home" is private,
link-local, CGNAT (Tailscale) and ULA ranges.

Stdlib, :mod:`domovoi.config_env_writer`, :mod:`domovoi.egress` and
:mod:`domovoi.net_safety` at import time.
"""

from __future__ import annotations

import hashlib
import ipaddress
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

from domovoi import config_env_writer, egress, net_safety, settings_file

log = logging.getLogger(__name__)

OLLAMA = "ollama"
OPENAI = "openai"
KINDS = (OLLAMA, OPENAI)

#: Settings field name → the .env key it is read from.
FIELDS: dict[str, str] = {
    "llm_kind": "LLM_KIND",
    "llm_openai_url": "LLM_OPENAI_URL",
    "llm_api_key": "LLM_API_KEY",
    "llm_openai_model": "LLM_OPENAI_MODEL",
    "llm_openai_tool_model": "LLM_OPENAI_TOOL_MODEL",
    "llm_openai_vision_model": "LLM_OPENAI_VISION_MODEL",
    "llm_plain_http_ok": "LLM_PLAIN_HTTP_OK",
    "llm_internet_ok": "LLM_INTERNET_OK",
}

MAX_URL_CHARS = 500
MAX_KEY_CHARS = 512
MAX_MODEL_CHARS = 200
_KEY_RE = re.compile(r"[A-Za-z0-9._~+/=:\-]+")
# Model names as these servers list them: "org/name:tag", a llama.cpp file
# path, an LM Studio name with spaces. Nothing that could end a line.
_MODEL_RE = re.compile(r"[A-Za-z0-9 ._:/\\@+\-\[\]()]+")
#: Cloud metadata services: never a model server.
_NEVER_ADDRESSES = frozenset({"169.254.169.254", "fd00:ec2::254"})

COMPUTER = "computer"
HOME = "home"
INTERNET = "internet"


class Refused(ValueError):
    """Domovoi won't use this address; ``str()`` is a plain sentence."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Endpoint:
    kind: str = OLLAMA
    url: str = ""
    api_key: str = field(default="", repr=False)
    model: str = ""
    tool_model: str = ""
    vision_model: str = ""
    #: The one origin an admin confirmed plain http to the internet for.
    plain_http_ok: str = ""
    #: The one origin an admin agreed to send to over the internet.
    internet_ok: str = ""
    #: Why the saved address can't be used, for the Models page.
    url_problem: str = ""
    #: Set for one call: never over the internet (the photo library).
    home_only: bool = False


@dataclass(frozen=True)
class Target:
    url: str
    host: str
    where: str
    #: The checked address to connect to, for a name.
    pin: str | None = None


_cache: tuple[tuple[Any, ...], Endpoint] | None = None


def _usable_key(key: str) -> str:
    return key if len(key) <= MAX_KEY_CHARS and _KEY_RE.fullmatch(key or "") else ""


_warned: set[str] = set()


def _from(values: Mapping[str, str]) -> Endpoint:
    def get(name: str) -> str:
        return str(values.get(FIELDS[name]) or "").strip()

    kind = OPENAI if get("llm_kind").lower() == OPENAI else OLLAMA
    # The address is made canonical here, once, whatever wrote it (the
    # dashboard, .env by hand, the environment, a restored backup): nothing
    # past this point sees what was typed. One that can't be is no address.
    url, problem = get("llm_openai_url"), ""
    if url:
        try:
            url = normalize_url(url)
        except Refused as e:
            url, problem = "", str(e)
            if kind == OPENAI and str(e) not in _warned:
                _warned.add(str(e))
                log.warning("the model server's address can't be used (%s): the AI waits", e)
    return Endpoint(
        kind=kind,
        url=url,
        url_problem=problem if kind == OPENAI else "",
        # A hand-set key with odd characters is no key: it would end up
        # in an HTTP library's error text.
        api_key=_usable_key(get("llm_api_key")),
        model=get("llm_openai_model"),
        tool_model=get("llm_openai_tool_model"),
        vision_model=get("llm_openai_vision_model"),
        plain_http_ok=get("llm_plain_http_ok"),
        internet_ok=get("llm_internet_ok"),
    )


def _file_values(path: Path) -> tuple[dict[str, str], bool]:
    """The server choice as the file has it. A file that can't be read, or
    that was there and is now empty or gone, leaves the last one standing."""
    last = settings_file.kept.get(str(path))
    try:
        if not path.is_file() or (last is not None and path.stat().st_size == 0):
            return dict(last or {}), last is None and not path.exists()
        from dotenv import dotenv_values

        if "\0" in path.read_text(encoding="utf-8-sig"):  # what a power cut leaves
            return dict(last or {}), False
        values = {
            k.upper(): v for k, v in dotenv_values(path).items()
            if k.upper() in FIELDS.values() and v is not None
        }
    except (OSError, ValueError, UnicodeDecodeError):
        return dict(last or {}), False
    settings_file.kept[str(path)] = values
    return dict(values), True


def current() -> Endpoint:
    """The saved choice, live. One ``os.stat`` per call."""
    global _cache
    env = {k.upper(): v for k, v in os.environ.items() if k.upper() in FIELDS.values()}
    path = config_env_writer._ENV_FILE
    try:
        st = os.stat(path)
        # The inode too: a save replaces the file, and two inside one clock
        # tick can have the same size.
        stamp: tuple[int, ...] | None = (st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        stamp = None
    key = (tuple(sorted(env.items())), str(path), stamp)
    cached = _cache
    if cached is not None and cached[0] == key:
        return cached[1]
    values, read = _file_values(Path(path))
    value = _from({**values, **env})
    if read:  # a failed read is tried again at the next call
        _cache = (key, value)
    return value


def active() -> bool:
    """Whether an OpenAI-compatible server is what answers."""
    return current().kind == OPENAI


def model(role: str) -> str:
    """The model in use for ``role`` ("qa", "tool" or "vision"). With
    Ollama, exactly the ``ollama_*`` settings; with another server its own
    names, so switching back finds the Ollama choice untouched."""
    ep = current()
    if ep.kind != OPENAI:
        from domovoi.config import settings

        return {
            "qa": settings.ollama_model,
            "tool": settings.ollama_tool_model,
            "vision": settings.ollama_vision_model,
        }[role]
    if role == "vision":
        return ep.vision_model
    if role == "tool":
        return ep.tool_model or ep.model
    return ep.model


def server_url() -> str:
    """The address of whichever server answers."""
    ep = current()
    if ep.kind == OPENAI:
        return ep.url
    from domovoi.config import settings

    return str(settings.ollama_url or "")


# ─── The address ──────────────────────────────────────────────────────────


def normalize_url(url: object) -> str:
    """The base address to keep: scheme, host, optional port and path, with
    a trailing ``/v1`` dropped (Domovoi adds it). Raises :class:`Refused`."""
    text = str(url or "").strip()
    if not text:
        raise Refused("url", "Enter the server's address.")
    if len(text) > MAX_URL_CHARS:
        raise Refused("url", "That address is too long.")
    if any(c.isspace() or not c.isprintable() or c == "\\" for c in text):
        raise Refused("url", "That address has a space or an odd character in it.")
    if "://" not in text:
        text = "http://" + text
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise Refused("url", "That address can't be read.") from None
    if parts.scheme.lower() not in ("http", "https"):
        raise Refused("url", "The address must start with http:// or https://.")
    if "@" in parts.netloc:
        raise Refused("url", "Don't put a name or password in the address; use the API key box.")
    if parts.query or parts.fragment or "?" in text or "#" in text:
        raise Refused("url", "Leave off everything after a ? or # in the address.")
    # A path a library would rewrite on the way out can't be kept as one.
    if "%" in parts.path or any(piece in (".", "..") for piece in parts.path.split("/")):
        raise Refused("url", "Leave \".\", \"..\" and \"%\" out of the address's path.")
    host = (parts.hostname or "").rstrip(".")
    if not host or "%" in host or not re.fullmatch(r"[A-Za-z0-9._:\-]+", host):
        raise Refused("url", "That address has no usable computer name in it.")
    netloc = f"[{host}]" if ":" in host else host.lower()
    if port is not None:
        netloc += f":{port}"
    # Every trailing "/v1" (Domovoi adds its own), so that doing this twice
    # changes nothing.
    path = parts.path.rstrip("/")
    while path.endswith("/v1"):
        path = path[:-3].rstrip("/")
    return f"{parts.scheme.lower()}://{netloc}{path}"


def origin(url: str) -> str:
    parts = urlsplit(url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return f"{parts.scheme}://{(parts.hostname or '').lower()}:{port}"


def _embedded(address: Any) -> Any:
    """The IPv4 address an IPv6 one carries (mapped or NAT64), else itself."""
    if address.version == 6:
        if address.ipv4_mapped is not None:
            return address.ipv4_mapped
        if address in ipaddress.ip_network("64:ff9b::/96"):
            return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    return address


def classify(host: str) -> tuple[str, list[str]]:
    """(:data:`COMPUTER`, :data:`HOME` or :data:`INTERNET`, addresses) for a
    host, resolving a name. Blocks on DNS. Raises :class:`Refused` for a
    name that can't be found."""
    literal = net_safety.parse_ip_literal(host)
    try:
        found = [literal] if literal is not None else net_safety.resolve_host(host)
    except Exception:  # noqa: BLE001 — any lookup failure
        found = []
    addresses = [ipaddress.ip_address(str(a).split("%")[0]) for a in found]
    if not addresses:
        raise Refused("unresolved", f"Couldn't find a computer called {host}.")
    if any(str(_embedded(a)) in _NEVER_ADDRESSES for a in addresses):
        raise Refused("url", "That address is a cloud system service, not a model server.")
    addresses.sort(key=lambda a: a.version)  # IPv4 first
    texts = [str(a) for a in addresses]
    if all(a.is_loopback or a.is_unspecified for a in addresses):
        return COMPUTER, texts
    if any(net_safety.is_public_address(a) and not a.is_unspecified for a in addresses):
        return INTERNET, texts
    return HOME, texts


def check(
    url: str, *, plain_http_ok: str = "", internet_ok: str = "", home_only: bool = False,
    canonical: bool = False,
) -> Target:
    """Whether Domovoi may send to ``url`` now. ``internet_ok`` and
    ``plain_http_ok`` are the origins an admin agreed to; a name that has
    moved to the internet since isn't covered. ``home_only`` refuses the
    internet whatever was agreed. Blocks on DNS. Raises :class:`Refused`."""
    if not canonical:  # an address just typed
        url = normalize_url(url)
    elif not url:
        raise Refused("url", "Enter the server's address.")
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    offline = egress.internet_turned_off()
    offline_line = (
        f"Internet access is turned off for this home, and {host} isn't an address on your "
        "home network. Use an address like 192.168.x.x or a name ending in .local or .lan."
    )
    if offline and not egress.is_local_host(host):
        raise Refused("internet-off", offline_line)
    where, addresses = classify(host)
    if offline and where == INTERNET:
        raise Refused("internet-off", offline_line)
    if where == INTERNET and home_only:
        raise Refused("home-only", f"{host} is on the internet; this is only sent within your home.")
    if parts.scheme == "http" and where == INTERNET and plain_http_ok != origin(url):
        raise Refused(
            "plain-http",
            f"{host} is on the internet and the address isn't encrypted (http). "
            "Use https, or confirm it in Settings.",
        )
    if where == INTERNET and internet_ok != origin(url):
        raise Refused(
            "leaves-house",
            f"{host} is on the internet, which hasn't been agreed to. Save the server again in Settings.",
        )
    # A name is dialled at the address that was just judged, so it can't
    # answer with another one a moment later.
    literal = net_safety.parse_ip_literal(host) is not None
    pin = None if literal else addresses[0]
    return Target(url=url, host=host, where=where, pin=pin)


def confirmations(url: str, where: str) -> list[dict[str, str]]:
    """What an admin is told, and has to agree to, before this address is
    saved: a heading and three points. A server on this computer asks
    nothing."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    can = (
        "\u2022 What it can do: it decides when the house sets timers and reminders, changes your "
        "lists and plays music. It can't start calls, announcements, or anything that listens."
    )
    what = (
        "\u2022 What leaves this computer: what you say and type (with what Domovoi remembers "
        "about whoever is asking), the pictures, videos and documents you ask about, and earlier "
        "messages in a chat you carry on, answers about your photos included."
    )
    out: list[dict[str, str]] = []
    if where == HOME:
        out.append({"code": "leaves-computer", "title": "Send your words to another computer?",
                    "text": "\n\n".join([
                        what,
                        f"\u2022 Who gets it: whoever looks after the computer at {host}, on your home network.",
                        can,
                    ])})
    elif where == INTERNET:
        out.append({"code": "leaves-house", "title": "Send your words out over the internet?",
                    "text": "\n\n".join([
                        "This server is not in your home.",
                        what,
                        f"\u2022 Who gets it: the people who run {host}. They can read it and keep it, "
                        "and Domovoi can't take it back.",
                        can,
                    ])})
        if parts.scheme == "http":
            out.append({"code": "plain-http", "title": "Send it without encryption?", "text": (
                f"This address isn't encrypted (http): anyone between your house and {host} "
                "can read all of that, and your API key. Use https if the server has it."
            )})
    return out


def online_by_name(url: object) -> bool:
    """Whether the consent gate takes ``url``'s host for the internet on the
    name alone (a dotted name), whatever address it resolves to
    (``model_place.placement``)."""
    host = urlsplit(str(url or "")).hostname
    return bool(host) and not egress.is_local_host(host)


def agreeing_keys(changes: Mapping[str, str]) -> list[str]:
    """The ``model@server`` keys a save of ``changes`` agrees to: every model
    in it that the gate will take for the internet. Its cards name these."""
    from domovoi import model_place

    if changes.get("llm_kind") != OPENAI:
        return []
    url = changes.get("llm_openai_url") or ""
    online = bool(changes.get("llm_internet_ok")) or (
        online_by_name(url) and not egress.internet_turned_off())
    models = {changes.get(f"llm_openai_{n}") for n in ("model", "tool_model", "vision_model")}
    return sorted(f"{model_place.model_name(m, exact=True)}@{model_place.server_id(url)}"
                  for m in models if m and (online or model_place.cloud_name(m)))


def confirm_mark(keys: list[str]) -> str:
    """What ties a card's code to the keys it showed, so that a "yes" sent
    back after the model or the server changed counts for nothing."""
    return hashlib.sha256("\n".join(keys).encode("utf-8")).hexdigest()[:16]


def check_key(key: str) -> str:
    key = str(key or "").strip()
    if len(key) > MAX_KEY_CHARS or (key and not _KEY_RE.fullmatch(key)):
        raise Refused("key", "That doesn't look like an API key.")
    return key


def check_model(name: object) -> str:
    text = str(name or "").strip()
    if len(text) > MAX_MODEL_CHARS or (text and not _MODEL_RE.fullmatch(text)):
        raise Refused("model", "That model name has characters Domovoi can't keep.")
    return text


# ─── The admin's read and write ───────────────────────────────────────────


def view() -> dict[str, Any]:
    """What the Models page shows. The key is only ever "set" or not."""
    ep = current()
    return {
        "kind": ep.kind,
        "url": ep.url,
        "url_problem": ep.url_problem,
        "key_set": bool(ep.api_key),
        "model": ep.model,
        "tool_model": ep.tool_model,
        "vision_model": ep.vision_model,
        "locked": sorted(k for k in os.environ if k.upper() in FIELDS.values()),
        # Whether the model in use may only start the low-risk tools.
        "restricted": _restricted(),
    }


def _restricted() -> bool:
    from domovoi import ai_features, model_place

    # With AI off Ollama isn't asked where its models run, so it says nothing
    # about limits rather than showing another server's.
    if ai_features.turned_off() and current().kind == OLLAMA:
        return False
    return model_place.is_remote("tool") or model_place.is_remote("qa")


def key_for(url: str, given: str | None, saved: Endpoint) -> str:
    """The key to use with ``url``: the one just typed, else the saved one
    only when the address is the one it was saved for."""
    if given is not None:
        return check_key(given)
    if saved.api_key and saved.url and saved.url == url:
        return saved.api_key
    return ""


def plan_test(body: Mapping[str, Any]) -> Endpoint:
    """The endpoint a Test connection asks: the typed address, with the typed
    key, or the saved one only for the server it was saved for. Raises
    :class:`Refused`. Blocks on DNS."""
    saved = current()
    url = normalize_url(body.get("url") if body.get("url") is not None else saved.url)
    given = body.get("api_key")
    key = key_for(url, None if given is None else str(given), saved)
    confirmed = "plain-http" in (body.get("confirm") or [])
    same = bool(saved.url) and saved.url == url
    plain_ok = origin(url) if confirmed else (saved.plain_http_ok if same else "")
    # A test sends nothing about the household, so it needs no agreement
    # to reach the internet.
    check(url, plain_http_ok=plain_ok, internet_ok=origin(url))
    return Endpoint(kind=OPENAI, url=url, api_key=key, plain_http_ok=plain_ok, internet_ok=origin(url))


def plan_save(body: Mapping[str, Any]) -> tuple[dict[str, str], list[dict[str, str]]]:
    """(the settings to write, confirmations still needed) for a save
    request. Nothing is written here. Blocks on DNS. Raises
    :class:`Refused`."""
    saved = current()
    if view()["locked"]:
        raise Refused("locked", "This is set in the server's environment; change it there.")
    kind = str(body.get("kind") or saved.kind)
    if kind not in KINDS:
        raise Refused("kind", "Pick Ollama or an OpenAI-compatible server.")
    if kind == OLLAMA:
        # The key and the agreements belong to the server being left.
        return {"llm_kind": OLLAMA, "llm_api_key": "", "llm_plain_http_ok": "",
                "llm_internet_ok": ""}, []
    url = normalize_url(body.get("url") if body.get("url") is not None else saved.url)
    given = body.get("api_key")
    key = key_for(url, None if given is None else str(given), saved)
    names = {
        "llm_openai_model": ("model", saved.model),
        "llm_openai_tool_model": ("tool_model", saved.tool_model),
        "llm_openai_vision_model": ("vision_model", saved.vision_model),
    }
    changes = {
        name: check_model(body.get(key_name) if body.get(key_name) is not None else old)
        for name, (key_name, old) in names.items()
    }
    if not changes["llm_openai_model"]:
        raise Refused("model", "Pick a model for questions.")
    confirmed = {str(c) for c in (body.get("confirm") or [])}
    same_server = bool(saved.url) and saved.url == url
    plain_ok = origin(url) if "plain-http" in confirmed else (saved.plain_http_ok if same_server else "")
    # Checked as it will be once confirmed, so a refusal that isn't about
    # http is said first.
    target = check(url, plain_http_ok=origin(url), internet_ok=origin(url))
    from domovoi import model_place

    cloud = sorted({m for m in changes.values() if model_place.cloud_name(m)})
    if cloud and egress.internet_turned_off():
        raise Refused("internet-off", model_place.INTERNET_OFF_LINE)
    # A name kept from an earlier setup is new again when the server is added
    # (or moved): nobody has agreed to it for this one.
    added = saved.kind != OPENAI or not same_server
    new_cloud = [m for m in cloud if added or m not in (saved.model, saved.tool_model, saved.vision_model)]
    internet_before = same_server and saved.internet_ok == origin(url)
    needed = []
    if saved.kind != OPENAI or not same_server:
        needed = confirmations(url, target.where)
    elif target.where == INTERNET and (
        not internet_before or (url.startswith("http://") and plain_ok != origin(url))
    ):
        needed = confirmations(url, target.where)
    # What the gate will say: a dotted name counts as the internet even when
    # it resolves at home, so that is what is agreed to here.
    by_name = online_by_name(url) and not egress.internet_turned_off()
    online = target.where == INTERNET or by_name
    ask = new_cloud[:1]
    if not ask and added and by_name and target.where != INTERNET:
        ask = [changes["llm_openai_model"]]
    needed += [model_place.consent(m) for m in ask]
    if not needed and not added:
        # The same server over the internet with another model: asked again.
        swapped = [m for m in sorted({m for m in changes.values() if m})
                   if (online or model_place.cloud_name(m))
                   and m not in (saved.model, saved.tool_model, saved.vision_model)
                   and not model_place.agreed(m, url)]
        needed += [model_place.consent(m) for m in swapped]
    agreeing = sorted({m for m in changes.values()
                       if m and (online or model_place.cloud_name(m))})
    if needed and agreeing:
        needed = [{**needed[0], "text": needed[0]["text"] + "\n\nThis agrees to: "
                   + ", ".join(agreeing) + f" at {url}."}, *needed[1:]]
    changes.update({
        "llm_kind": OPENAI,
        "llm_openai_url": url,
        "llm_api_key": key,
        "llm_plain_http_ok": plain_ok if url.startswith("http://") else "",
        "llm_internet_ok": origin(url) if target.where == INTERNET else "",
    })
    keys = agreeing_keys(changes)
    if keys:
        mark = confirm_mark(keys)
        needed = [c if c["code"] == "plain-http" else {**c, "code": f"{c['code']}:{mark}"} for c in needed]
    needed = [c for c in needed if c["code"] not in confirmed]
    return changes, needed
