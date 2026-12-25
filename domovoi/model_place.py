"""Where a model request goes. The ONE answer to "is this model somewhere
else?", from the server AND the model a role actually uses; every gate asks
here (domovoi/tests/test_model_place.py keeps it that way).

Roles: ``tool`` (picks tools), ``qa`` (answers), ``vision`` (reads
pictures), ``chat_voice`` (chat voice mode, which has its own address and
model). ``model`` overrides the role's configured name (a chat thread's
own choice).

* :func:`is_remote` — anything but Ollama on this computer running a model
  that is on this computer. A remote model gets fewer tools and never
  reopens a room's microphone (domovoi/model_tools.py, domovoi/router.py).
* :func:`library_ok` — may the photo library, home videos, scanned pages
  and what was read or heard in them go there: this computer or one on the
  home network, and not a cloud model.

A cloud model served by a local Ollama is told two ways: its name
(``-cloud`` / ``:cloud``), and what Ollama says it is (``/api/show``
reports ``remote_host`` / ``remote_model`` for one, under any name). When
Ollama can't say, the model counts as remote.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import socket
import threading
import time
from urllib.parse import urlsplit

from domovoi import egress, llm_endpoint

log = logging.getLogger(__name__)

_HOST_NAMES = frozenset({"", "localhost", "host.docker.internal", "host.lima.internal", "0.0.0.0"})
_NONLOCAL_BIND = "/proc/sys/net/ipv4/ip_nonlocal_bind"

#: How long what Ollama said about a model stands.
_KNOWN_SEC = 60.0
#: And how long "it couldn't say" does.
_UNKNOWN_SEC = 5.0
#: One whole question to Ollama, and the longest answer read.
_PROBE_TIMEOUT_SEC = 2.0
_PROBE_MAX_BYTES = 2 * 1024 * 1024
#: The oldest answer about another computer's model still acted on while it
#: is asked again.
_STALE_SEC = 300.0

COMPUTER = "computer"
HOME = "home"
INTERNET = "internet"
_said: dict[tuple[str, str], tuple[float, bool | None]] = {}
_asking: set[tuple[str, str]] = set()
#: What a container or VM calls the computer it runs on.
_CONTAINER_NAMES = frozenset({"host.docker.internal", "host.lima.internal"})


def host_of(url: object) -> str | None:
    """The host of a server address as the model libraries read it (no
    ``http://`` needed); "" for no address, None when it can't be read."""
    text = str(url or "").strip()
    if not text:
        return ""
    try:
        return urlsplit(text if "://" in text else "http://" + text).hostname or None
    except ValueError:
        return None


def this_computer(host: str) -> bool:
    """Whether ``host``, as written in an address, is this computer:
    ``localhost`` and loopback, an address this computer has, its own name,
    and what a container or VM calls the computer it runs on."""
    host = str(host or "").strip().lower().strip("[]").rstrip(".")
    if host in _HOST_NAMES or host.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host.split("%")[0])
    except ValueError:
        name = socket.gethostname().lower()
        return bool(name) and host in (name, f"{name}.local")
    if address.is_loopback or address.is_unspecified:
        return True
    try:
        with open(_NONLOCAL_BIND, encoding="ascii") as f:
            if f.read(8).strip() == "1":
                return False  # any address binds there: binding says nothing
    except OSError:
        pass
    # Only an address of this computer's own can be bound.
    family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as probe:
            probe.bind((str(address), 0))
        return True
    except OSError:
        return False


def cloud_name(model: object) -> bool:
    return str(model or "").strip().lower().endswith(("-cloud", ":cloud"))


#: Ollama has no model of that name, so there is nothing to send to.
MISSING = "missing"


def ask_ollama(url: str, model: str) -> bool | str | None:
    """What the Ollama at ``url`` says ``model`` is: True for a cloud model,
    False for one on that computer, None when it can't say."""
    import httpx

    base = url if "://" in url else "http://" + url
    deadline = time.monotonic() + _PROBE_TIMEOUT_SEC
    try:
        with httpx.Client(timeout=_PROBE_TIMEOUT_SEC, trust_env=False, follow_redirects=False) as client:
            with client.stream("POST", base.rstrip("/") + "/api/show", json={"model": model},
                               headers={"Accept-Encoding": "identity"}) as response:
                # Ollama's own "model 'x' not found"; another server's bare
                # 404 (no such route) says nothing about the model.
                missing = response.status_code == 404
                if response.status_code != 200 and not missing:
                    return None
                body = b""
                for piece in response.iter_raw():
                    body += piece
                    if len(body) > _PROBE_MAX_BYTES or time.monotonic() > deadline:
                        return None
        payload = json.loads(body)
        if missing:
            said = payload.get("error") if isinstance(payload, dict) else None
            return MISSING if "not found" in str(said or "").lower() else None
    except Exception as e:  # noqa: BLE001 — unknown
        log.debug("couldn't ask what %s is: %s", model, type(e).__name__)
        return None
    if not isinstance(payload, dict):
        return None
    return bool(payload.get("remote_host") or payload.get("remote_model"))


def _model_state(url: str, model: str, *, wait: bool) -> bool | None:
    """Whether ``model`` on the Ollama at ``url`` runs elsewhere (a cloud
    model): True, False, or None when that isn't known (yet). ``wait``: ask
    now rather than answer None while another computer is asked."""
    if cloud_name(model):
        return True
    from domovoi.config import settings

    if not model or settings.use_stubs:
        return False
    key = (url, model)
    hit = _said.get(key)
    now = time.monotonic()
    if hit is not None and hit[0] > now:
        return hit[1]
    host = host_of(url)
    if wait or (host is not None and this_computer(host)):
        return _refresh(url, model)  # this computer answers in milliseconds
    # Another computer's Ollama isn't waited for on a voice turn: what it
    # said lately stands while it is asked again.
    if key not in _asking:
        _asking.add(key)
        try:
            threading.Thread(target=_refresh, args=(url, model), daemon=True).start()
        except RuntimeError:
            _asking.discard(key)
    if hit is None or now - hit[0] > _STALE_SEC:
        return None
    return hit[1]


def _cloud_model(url: str, model: str) -> bool:
    """:func:`_model_state` with unknown counted as elsewhere."""
    return _model_state(url, model, wait=False) is not False


def _refresh(url: str, model: str) -> bool | None:
    try:
        answer = ask_ollama(url or "http://localhost:11434", model)
        keep = _UNKNOWN_SEC if answer is None or answer == MISSING else _KNOWN_SEC
        if answer == MISSING:
            answer = False  # asked again soon: it may be pulled
        _said[(url, model)] = (time.monotonic() + keep, answer)
        return answer
    finally:
        _asking.discard((url, model))


def _ollama_role(role: str, model: str | None) -> tuple[str, str]:
    """(server address, model) of an Ollama role."""
    from domovoi.config import settings

    url = str(settings.ollama_url or "")
    if role == "chat_voice":
        base = str(settings.letta_ollama_base_url or "").rstrip("/").removesuffix("/v1")
        host = host_of(base)
        # Blank, or a container's name for this computer: the house's own
        # address is how this process reaches it.
        if base and host not in _CONTAINER_NAMES:
            url = base
        name = str(model or settings.letta_model or "").removeprefix("ollama/")
        return url, name
    names = {"tool": settings.ollama_tool_model, "qa": settings.ollama_model,
             "vision": settings.ollama_vision_model}
    return url, str(model or names[role] or "").strip()


def is_remote(role: str, model: str | None = None) -> bool:
    """Whether ``role``'s model is anything but one on this computer, run by
    Ollama here."""
    if role != "chat_voice" and llm_endpoint.active():
        return True
    url, name = _ollama_role(role, model)
    if role == "chat_voice":
        from domovoi.config import settings

        # Chat voice mode's own server (Letta) elsewhere is elsewhere.
        letta = host_of(settings.letta_base_url)
        if letta is None or not this_computer(letta):
            return True
    host = host_of(url)
    if host is None or not this_computer(host):
        return True
    return _cloud_model(url, name)


def agent_is_remote(model: object, endpoint: object) -> bool:
    """:func:`is_remote` for a chat voice agent as it was made: it keeps
    the model and address it was created with. Unknown is remote."""
    name = str(model or "").strip().removeprefix("ollama/")
    host = host_of(endpoint)
    if not name or not host or not this_computer(host):
        return True
    url, _ = _ollama_role("chat_voice", name)
    return _cloud_model(url, name)


def placement(role: str, model: str | None = None, *, url: str | None = None,
              wait: bool = True) -> str | None:
    """Where what is sent to ``role``'s model ends up: :data:`COMPUTER`,
    :data:`HOME`, :data:`INTERNET`, or None when it can't be told (which
    every gate treats as the internet). ``url`` asks about an Ollama address
    that isn't saved yet. Blocks on DNS, and with ``wait`` on Ollama."""
    if role != "chat_voice" and url is None and llm_endpoint.active():
        if cloud_name(model or llm_endpoint.model(role)):
            return INTERNET
        host = host_of(llm_endpoint.current().url)
        if not host:
            return None
        if not egress.is_local_host(host):
            return INTERNET
        # A home-looking name can still answer with a public address.
        try:
            where = llm_endpoint.classify(host)[0]
        except llm_endpoint.Refused:
            return INTERNET
        return where
    server, name = _ollama_role(role, model)
    if url is not None:
        server = url
    host = host_of(server)
    if host is None:
        return None
    here = not host or this_computer(host)
    if role == "chat_voice":
        from domovoi.config import settings

        letta = host_of(settings.letta_base_url)
        if letta is None or (letta and not (this_computer(letta) or egress.is_local_host(letta))):
            return INTERNET
    if not host or this_computer(host):
        pass
    else:
        if not egress.is_local_host(host):
            return INTERNET
        try:
            if llm_endpoint.classify(host)[0] == llm_endpoint.INTERNET:
                return INTERNET
        except llm_endpoint.Refused as e:
            # A name nothing answers to (a container's) has nowhere to send to.
            if e.code != "unresolved":
                return INTERNET
    cloud = _model_state(server, name, wait=wait)
    if cloud is None:
        return None
    if cloud:
        return INTERNET
    if role == "chat_voice":
        from domovoi.config import settings

        here = here and this_computer(host_of(settings.letta_base_url) or "")
    return COMPUTER if here else HOME


def library_state(role: str, model: str | None = None) -> bool | None:
    """:func:`library_ok`, or None while it isn't known."""
    where = placement(role, model)
    return None if where is None else where != INTERNET


def library_ok(role: str, model: str | None = None, *, wait: bool = True) -> bool:
    """Whether the library, scans and what is in them may go to ``role``'s
    model. Blocks on DNS, and with ``wait`` on Ollama."""
    return placement(role, model, wait=wait) in (COMPUTER, HOME)


INTERNET_OFF_LINE = (
    "The AI model that is picked runs on the internet, or Domovoi can't tell that it doesn't, and "
    "internet access is turned off. Pick a model that runs at home."
)


UNSURE_LINE = (
    "Internet access is turned off, and Domovoi can't check just now that the AI model runs at home, "
    "so it isn't used."
)
CHAT_VOICE_ONLINE_LINE = (
    "Chat mode's model runs on the internet, or Domovoi can't tell that it doesn't, so chat mode "
    "stays off. Pick a model that runs at home for it."
)


def agent_is_internet(model: object, endpoint: object) -> bool:
    """A chat voice agent as it was made: whether what is said to it may
    reach the internet. Unknown counts."""
    name = str(model or "").strip().removeprefix("ollama/")
    host = host_of(endpoint)
    if not name or not host or not (this_computer(host) or egress.is_local_host(host)):
        return True
    url, _ = _ollama_role("chat_voice", name)
    return _model_state(url, name, wait=True) is not False


async def chat_voice_refusal() -> str | None:
    """Why chat voice mode may not be used now, or None. Its model is set in
    the server's settings file only, so there is nowhere to agree to one on
    the internet: it isn't used."""
    import asyncio

    from domovoi.clients.letta import get_letta_client

    where = await asyncio.to_thread(placement, "chat_voice")
    if where in (COMPUTER, HOME):
        made_online = getattr(get_letta_client(), "agents_internet", None)
        if made_online is None or not await made_online():
            return None
        where = INTERNET
    if egress.internet_turned_off():
        return UNSURE_LINE if where is None else INTERNET_OFF_LINE
    return CHAT_VOICE_ONLINE_LINE


def offline_refusal(role: str, model: str | None = None, *, url: str | None = None) -> str | None:
    """With internet access No, the plain reason a model that isn't known to
    run at home isn't used; else None. Blocks."""
    if not egress.internet_turned_off():
        return None
    from domovoi.config import settings

    if settings.use_stubs and not cloud_name(model or llm_endpoint.model(role)):
        return None
    where = placement(role, model, url=url)
    if where in (COMPUTER, HOME):
        return None
    return UNSURE_LINE if where is None else INTERNET_OFF_LINE


def consent(model: str) -> dict[str, str]:
    """What is agreed to before a model that runs on the internet is used."""
    return {
        "code": "model-internet",
        "title": "Send your words out over the internet?",
        "text": "\n\n".join([
            f"The model {model} runs on the internet, not in your home (or Domovoi can't tell that it doesn't).",
            "\u2022 What leaves this computer: what you say and type, with what Domovoi remembers about "
            "whoever is asking, earlier messages in a chat you carry on, and the pictures, videos and "
            "documents you ask about.",
            "\u2022 Who gets it: the company that runs that model. They can read it and keep it, and "
            "Domovoi can't take it back.",
            "\u2022 What it can do: it decides when the house sets timers and reminders, changes your "
            "lists and plays music. It can't start calls, announcements, or anything that listens.",
        ]),
    }


# ─── Attachments to a model on the internet ──────────────────────────────
# Agreed to once per model and server, and kept in the settings file (both
# processes read it live). A model chosen before this was asked for has its
# words going there already; its attachments wait until an admin agrees.

_AGREED = "llm_internet_agreed"


def _agreement(model: str) -> str:
    from domovoi.config import settings

    return f"{model}@{str(settings.ollama_url or '').strip().rstrip('/')}"


def _agreements() -> set[str]:
    from domovoi.config_env_writer import get_value

    try:
        return set(str(get_value(_AGREED) or "").split())
    except (OSError, ValueError, UnicodeDecodeError):
        return set()


def remember_agreed(models: list[str], *, url: str | None = None) -> None:
    """Keep the agreement for ``models`` on the Ollama at ``url`` (default:
    the one in use). Raises when the settings file can't be written."""
    from domovoi.config import settings
    from domovoi.config_env_writer import write_env_values

    server = str(url if url is not None else settings.ollama_url or "").strip().rstrip("/")
    new = {f"{m}@{server}" for m in models if m} - _agreements()
    if new:
        write_env_values({_AGREED: " ".join(sorted(_agreements() | new))})


def remember_current() -> None:
    """The Models page's "send them there too": every model in use now."""
    remember_agreed([m["model"] for m in internet_models() if m["role"] != "chat voice mode"])


def agreed(role: str, model: str | None = None) -> bool:
    """Whether an admin agreed to send attachments to this internet model."""
    name = model or llm_endpoint.model(role)
    if llm_endpoint.active():
        # Another kind of server is only ever saved through its own
        # agreements, for the models saved with it.
        return name in {llm_endpoint.model(r) for r in ("qa", "tool", "vision")}
    return _agreement(name) in _agreements()


ATTACHMENTS_NOT_AGREED = (
    "I haven't sent that: the AI model runs on the internet, and nobody has agreed to send it attached "
    "pictures, documents or videos yet. An admin can agree in Settings → Chat & AI → Models, or pick a "
    "model that runs at home."
)
ATTACHMENTS_UNSURE = (
    "I haven't sent that: Domovoi can't check just now where the AI model runs. Try again in a moment."
)


def attachments_refusal(role: str, model: str | None = None) -> str | None:
    """Why attached pictures, documents and videos may not go to ``role``'s
    model now, or None when they may. Blocks."""
    where = placement(role, model)
    if where in (COMPUTER, HOME) or (where is not None and agreed(role, model)):
        return None
    if egress.internet_turned_off():
        return UNSURE_LINE if where is None else INTERNET_OFF_LINE
    return ATTACHMENTS_UNSURE if where is None else ATTACHMENTS_NOT_AGREED


def attachments_consent(model: str) -> dict[str, str]:
    """What is asked about a model whose words already go to it."""
    return {
        "code": "model-internet-attachments",
        "title": "Send attachments there too?",
        "text": "\n\n".join([
            f"The model {model} runs on the internet, not in your home (or Domovoi can't tell that it doesn't). "
            "What you say and type already goes to it, with what Domovoi remembers about whoever is asking "
            "and earlier messages in a chat.",
            "\u2022 Agree to also send it the pictures, documents and videos attached in chat. Until then "
            "they aren't sent, and a chat that has one waits; other chats work as before.",
            "\u2022 Who gets them: the company that runs that model. They can read and keep them, and "
            "Domovoi can't take them back.",
        ]),
    }


def internet_models() -> list[dict[str, str]]:
    """The jobs whose model runs on the internet now, for the notices."""
    from domovoi.config import settings

    roles = [("tool", "working out commands"), ("qa", "questions"), ("vision", "pictures")]
    if getattr(settings, "chat_mode_enabled", False):
        roles.append(("chat_voice", "chat voice mode"))
    out = []
    for role, label in roles:
        if role == "chat_voice":
            name = str(settings.letta_model or "").removeprefix("ollama/")
        else:
            name = llm_endpoint.model(role)
        if name and placement(role) == INTERNET:
            entry = {"role": label, "model": name}
            if role != "chat_voice" and not egress.internet_turned_off() and not agreed(role):
                entry["ask"] = attachments_consent(name)
            out.append(entry)
    return out


def config_consent(changes: dict, confirmed: bool) -> tuple[dict[str, str], list[dict[str, str]]]:
    """For a settings save: (fields refused with why, the agreements still
    needed) for any model or Ollama address that would newly send words to
    the internet. Blocks."""
    from domovoi.config import settings

    from domovoi.config_env_writer import get_value

    fields = {"ollama_model": "qa", "ollama_tool_model": "tool", "ollama_vision_model": "vision"}
    # The address as the next restart reads it: a saved one isn't live yet.
    in_env = next((v for k, v in os.environ.items() if k.upper() == "OLLAMA_URL"), None)
    saved_url = str(in_env or get_value("ollama_url") or settings.ollama_url or "")
    new_url = changes.get("ollama_url")
    url = str(new_url) if new_url is not None else None
    refused: dict[str, str] = {}
    needed: list[dict[str, str]] = []
    if llm_endpoint.active():
        return refused, needed  # these don't apply while another server answers
    for field_name, role in fields.items():
        if field_name not in changes and url is None:
            continue
        name = str(changes.get(field_name, getattr(settings, field_name)) or "").strip()
        if not name:
            continue
        server = url if url is not None else saved_url
        if name == getattr(settings, field_name) and server == saved_url:
            continue
        where = placement(role, name, url=server)
        if where in (COMPUTER, HOME):
            continue
        key = field_name if field_name in changes else "ollama_url"
        if egress.internet_turned_off():
            refused[key] = INTERNET_OFF_LINE
        elif confirmed:
            try:
                remember_agreed([name], url=server)
            except (OSError, ValueError) as e:
                log.warning("couldn't keep the agreement for a model: %s", type(e).__name__)
        elif not confirmed:
            refused[key] = (f"{name} runs on the internet. Domovoi asks before using it: "
                            "choose it on the dashboard and agree to what it says.")
            if not any(c["model"] == name for c in needed):
                needed.append({**consent(name), "model": name})
    return refused, needed
