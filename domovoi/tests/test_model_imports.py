"""Which files may talk over the network at all (domovoi/model_place.py).

A file that imports an HTTP or model library, opens raw sockets or imports by
a name worked out at run time is listed here. A new one fails until someone
says whether it can reach a model server, and if it can, how the consent gate
holds it.

This is a guard rail, not a control. It reads the source, so it can't see:
what a listed file does with its library beyond the sends counted below; a
module named at run time (the files doing that are listed, not followed); a
client handed around as an object or built through ``getattr``, ``exec`` or
``eval``; a subprocess running a network tool; a library not named here; or
what an add-on installed later does.
"""

from __future__ import annotations

import ast
import re
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

LIBRARIES = ("httpx", "requests", "aiohttp", "urllib.request", "urllib3", "http.client",
             "websockets", "ollama", "openai", "letta_client")

#: May send the household's words to a model, and how it is held: the file
#: must use that name.
SENDS_WORDS = {
    "domovoi/clients/ollama.py": ("model_place.judge(", "consent_transport("),
    "domovoi/clients/openai_compat.py": ("JudgedTarget",),
    "domovoi/clients/letta.py": ("agent_is_internet",),
    "domovoi/sdk/http.py": ("ai_features.client_class()", "_client_class()"),
    "domovoi/ai_features.py": ("model_place.judge_request(",),
}
#: Reaches a model server, with a model's name at most.
NAMES_ONLY = {
    "domovoi/model_place.py": "asks the server where a model runs",
    "domovoi/chat_video/runner.py": "unloads a model",
    "domovoi/smart_memory.py": "sets how long a model stays loaded",
    "domovoi/handlers/homelab.py": "asks whether the server answers",
    "web/backend/api/models.py": "lists, downloads and removes models",
}
#: Doesn't reach a model server.
ELSEWHERE = {
    "domovoi/away/bridge.py": "this house, for a phone away from home",
    "domovoi/away/loopback.py": "this house's own services",
    "domovoi/calendar_feeds.py": "calendar feeds",
    "domovoi/clients/listenbrainz.py": "ListenBrainz",
    "domovoi/clients/lrclib.py": "lyrics",
    "domovoi/clients/musicbrainz.py": "MusicBrainz",
    "domovoi/clients/searxng.py": "the search service",
    "domovoi/clients/tts.py": "the speech server",
    "domovoi/clients/whisper_remote.py": "the speech-to-text server",
    "domovoi/egress.py": "the internet answer's own hooks",
    "domovoi/fast_lane.py": "pinned speech model downloads",
    "domovoi/kit_builder/fetch.py": "satellite kit downloads",
    "domovoi/llm_activity.py": "names model request types, sends none",
    "domovoi/lookup_web.py": "web lookups",
    "domovoi/model_slots.py": "the model queue; holds no request",
    "domovoi/net_safety.py": "address checks",
    "domovoi/player_relay.py": "music relayed to rooms",
    "domovoi/plugins_runtime/installer.py": "plugin downloads",
    "domovoi/plugins_runtime/update_check.py": "plugin update checks",
    "domovoi/recipes/fetch.py": "recipe pages",
    "domovoi/satellite_media/fetchers.py": "satellite media downloads",
    "domovoi/satellite_setup.py": "satellite setup downloads",
    "domovoi/webkit.py": "the dashboard's request types",
    "domovoi/handlers/spoken_audio.py": "spoken books and podcasts",
    "domovoi/podcast_artwork.py": "podcast pictures",
    "domovoi/sdk/facade.py": "hands plugins the client of sdk/http.py",
    "domovoi/sdk/testing.py": "plugin tests",
    "domovoi/update_notice.py": "update notices",
    "domovoi/workers/library_cover_art.py": "cover art",
    "web/backend/api/podcasts.py": "podcast lookups",
    "web/backend/plugin_host.py": "the web plugins' client, built on ai_features.client_class",
    "domovoi/workers/library_enricher.py": "music metadata",
    "domovoi/workers/podcast_feed_poller.py": "podcast feeds",
    "web/backend/api/acquisitions.py": "calls the core",
    "web/backend/api/away.py": "calls the core",
    "web/backend/api/capabilities.py": "calls the core",
    "web/backend/api/chat.py": "calls the core; its model requests are clients.ollama.chat_stream",
    "web/backend/api/chat_doc_jobs.py": "its model requests are clients.ollama.chat_stream",
    "web/backend/api/fonts.py": "font downloads",
    "web/backend/api/offline_kit.py": "offline kit downloads",
    "web/backend/api/plugins.py": "calls the core",
    "web/backend/api/printers.py": "printers",
    "web/backend/api/satellites.py": "calls the core",
    "web/backend/api/support_sessions.py": "support connections",
    "web/backend/api/thumb_prefetch.py": "thumbnails",
    "web/backend/core_restart.py": "calls the core",
    "web/backend/domovoi_client.py": "calls the core",
    "web/backend/main.py": "calls the core",
    "web/backend/model_slot_client.py": "the core's model queue",
}

#: A bundled add-on's own network code is outside the gate, so it is listed.
PLUGINS_ELSEWHERE = {
    "plugins/radio/domovoi_plugin_radio/clients/icy_metadata.py": "station titles",
    "plugins/radio/domovoi_plugin_radio/clients/shazam_stream.py": "a station's audio",
    "plugins/radio/domovoi_plugin_radio/relay.py": "station audio relayed to rooms",
}
#: Calls that hand out an HTTP client without the caller importing a library.
_FACTORIES = {"async_client", "sync_client", "client_class", "HttpFactory"}
#: Every send in a file that reaches a model server, by what it is called on.
#: A new one is added here on purpose, with its gate.
SENDS = {
    "domovoi/clients/ollama.py": {
        "openai_compat.stream": 1,   # takes the judged target
        "c.stream": 2,               # chat_stream (judged), a model download
        "c.request": 1, "c.post": 1,  # model names only
        "self._client.chat": 3,      # behind consent_transport
        "self._inner.handle_async_request": 1,  # the slot transport
    },
    "domovoi/clients/openai_compat.py": {"self.client.stream": 1, "call.stream": 2},  # judged target, or a listing
    "domovoi/clients/letta.py": {},
    "domovoi/sdk/http.py": {
        "c.post": 1,  # keeps a model loaded: its name only
        "self._inner.handle_async_request": 1, "super().send": 1,  # under the client's judged last step
    },
    "domovoi/ai_features.py": {"super()._send_single_request": 2},  # the judged last step
    "domovoi/model_place.py": {"client.stream": 4, "self._inner.handle_async_request": 1},
    "domovoi/chat_video/runner.py": {"c.post": 1},
    "domovoi/smart_memory.py": {"c.post": 1},
    "domovoi/handlers/homelab.py": {},
    "web/backend/api/models.py": {},
}
_SEND_CALLS = {"post", "put", "patch", "stream", "request", "send", "chat", "generate", "embed",
               "_send_single_request", "handle_async_request"}

#: A model request's path, and the fields that carry words.
_SEND_PATH = re.compile(r"\}/(?:api/(?:chat|generate|embed|embeddings)|v1/(?:chat/completions|completions|embeddings))$")
_WORDS = {"messages", "prompt", "images"}


def _sources() -> dict[str, str]:
    return {
        path.relative_to(ROOT).as_posix(): path.read_text(encoding="utf-8")
        for base in ("domovoi", "web/backend") for path in (ROOT / base).rglob("*.py")
        if "tests" not in path.parts and ".venv" not in path.parts
    }


def _is_library(name: str) -> bool:
    return name == "urllib" or any(name == lib or name.startswith(lib + ".") for lib in LIBRARIES)


def _by_name(node: ast.AST) -> list[ast.expr]:
    """The module names given to ``import_module`` / ``__import__``."""
    if isinstance(node, ast.Call) and ast.unparse(node.func).split(".")[-1] in ("import_module", "__import__"):
        return node.args[:1]
    return []


def _imports(source: str) -> bool:
    for node in ast.walk(ast.parse(source)):
        if any(isinstance(a, ast.Constant) and _is_library(str(a.value)) for a in _by_name(node)):
            return True
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            # A library passed on by another module counts as the library.
            # (``domovoi.clients.ollama`` is this house's own, gated, client.)
            if node.module != "domovoi.clients" and any(
                    a.name != "urllib" and _is_library(a.name) for a in node.names):
                return True
            if node.level:
                continue
            names = [node.module or ""] + [f"{node.module}.{a.name}" for a in node.names]
        else:
            continue
        if any(_is_library(n) and not (n == "urllib" and isinstance(node, ast.ImportFrom)) for n in names):
            return True
    return False


def _opens_sockets(source: str) -> bool:
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [a.name for a in node.names] + ([node.module or ""] if not node.level else [])
        elif isinstance(node, ast.Call) and ast.unparse(node.func).split(".")[-1] == "open_connection":
            return True
        else:
            names = [str(a.value) for a in _by_name(node) if isinstance(a, ast.Constant)]
        if any(n.split(".")[0] in ("socket", "ssl") for n in names):
            return True
    return False


#: Opens a socket or speaks TLS itself. None of these carries a model request.
RAW_SOCKETS = {
    "domovoi/away/loopback.py", "domovoi/calls_away.py", "domovoi/clients/mpd.py",
    "domovoi/clients/mpd_protocol.py", "domovoi/connectivity.py", "domovoi/doc_sandbox/serve.py",
    "domovoi/docker_names.py", "domovoi/friend_houses/loopback.py", "domovoi/help_desk/known.py",
    "domovoi/lan_address.py", "domovoi/lan_name/service.py", "domovoi/model_place.py",
    "domovoi/mpd_provisioner.py", "domovoi/net_safety.py", "domovoi/onlink.py",
    "domovoi/printing/discovery.py",
    "domovoi/printing/http11.py", "domovoi/printing/lan_target.py", "domovoi/printing/mdns.py",
    "domovoi/sd_notify.py", "domovoi/server_identity.py", "domovoi/streaming.py",
    "domovoi/usb_stick/stick/room/console.py", "web/backend/short_address.py",
    "plugins/radio/domovoi_plugin_radio/clients/rtl_sdr.py",
}
#: Imports a module whose name is worked out at run time.
IMPORTS_BY_NAME = {
    "domovoi/doc_sandbox/serve.py", "domovoi/feature_flags.py", "domovoi/plugins_runtime/isolated_runner.py",
    "domovoi/plugins_runtime/loader.py", "domovoi/sdk/__init__.py", "web/backend/plugin_host.py",
}


def _all_sources() -> dict[str, str]:
    return {**_sources(), **{
        path.relative_to(ROOT).as_posix(): path.read_text(encoding="utf-8")
        for path in (ROOT / "plugins").rglob("*.py") if "tests" not in path.parts
    }}


def test_every_file_with_raw_sockets_or_run_time_imports_is_listed() -> None:
    sources = _all_sources()
    assert {n for n, s in sources.items() if _opens_sockets(s)} == RAW_SOCKETS
    assert {n for n, s in sources.items() if any(
        not isinstance(a, ast.Constant) for node in ast.walk(ast.parse(s)) for a in _by_name(node))
    } == IMPORTS_BY_NAME


@pytest.mark.parametrize("source", [
    "import importlib\nimportlib.import_module('httpx')", "__import__('aiohttp')",
    "from domovoi.somewhere import httpx", "from .shared import websockets",
    "import urllib\n", "from urllib import request",
])
def test_the_guard_sees_the_roundabout_imports(source) -> None:
    assert _imports(source)


@pytest.mark.parametrize("source", [
    "from urllib.parse import urlsplit", "from domovoi.clients import ollama", "from urllib import parse",
])
def test_the_guard_leaves_the_ordinary_ones(source) -> None:
    assert not _imports(source)


def _is_factory(name: str) -> bool:
    # A wrapper that returns a client is named for it.
    return name in _FACTORIES or name.endswith("http_client")


def _factory_users() -> set[str]:
    """Files that build an HTTP client without importing a library."""
    return {
        name for name, source in _sources().items()
        if name != "domovoi/egress.py"
        and (any(_is_factory(ast.unparse(call.func).split(".")[-1]) for call in _calls(source))
             or any(isinstance(node, ast.ImportFrom) and any(_is_factory(a.name) and a.asname for a in node.names)
                    for node in ast.walk(ast.parse(source))))
    }


def test_every_file_that_can_reach_the_network_is_listed() -> None:
    found = {name for name, source in _sources().items() if _imports(source)}
    listed = set(SENDS_WORDS) | set(NAMES_ONLY) | set(ELSEWHERE)
    assert found - listed == set(), "say here whether it reaches a model server, and how it is held"
    assert listed - found - _factory_users() == set(), "no longer uses the network: take it off the list"
    assert len(listed) == len(SENDS_WORDS) + len(NAMES_ONLY) + len(ELSEWHERE)


def test_the_files_that_send_words_go_through_the_gate() -> None:
    sources = _sources()
    for name, held_by in SENDS_WORDS.items():
        assert any(mark in sources[name] for mark in held_by), name


def test_no_other_file_sends_words_to_a_model() -> None:
    for name, source in _sources().items():
        if name not in NAMES_ONLY and name not in ELSEWHERE:
            continue
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.JoinedStr) and node.values:
                last = node.values[-1]
                path = str(last.value) if isinstance(last, ast.Constant) else ""
                if name in NAMES_ONLY:
                    continue
                assert not _SEND_PATH.search("}" + path), (name, node.lineno)
            elif isinstance(node, ast.Dict) and name in NAMES_ONLY and name != "domovoi/model_place.py":
                keys = {k.value for k in node.keys if isinstance(k, ast.Constant)}
                if "model" in keys:
                    assert not keys & _WORDS, (name, node.lineno)


def _calls(source: str):
    return [node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Call)]


def test_a_client_factory_is_used_only_by_listed_files() -> None:
    listed = set(SENDS_WORDS) | set(NAMES_ONLY) | set(ELSEWHERE)
    assert _factory_users() - listed == set(), "it builds an HTTP client: list it"


def test_a_bundled_add_on_with_its_own_network_code_is_listed() -> None:
    found = {
        path.relative_to(ROOT).as_posix() for path in (ROOT / "plugins").rglob("*.py")
        if "tests" not in path.parts and _imports(path.read_text(encoding="utf-8"))
    }
    assert found == set(PLUGINS_ELSEWHERE), "say here that it reaches no model server"


def test_every_send_in_a_file_that_reaches_a_model_is_counted() -> None:
    assert set(SENDS) == set(SENDS_WORDS) | set(NAMES_ONLY)
    sources = _sources()
    for name, expected in SENDS.items():
        found = Counter(
            ast.unparse(call.func) for call in _calls(sources[name])
            if isinstance(call.func, ast.Attribute) and call.func.attr in _SEND_CALLS
            and ast.unparse(call.func.value) not in ("router", "app")
        )
        assert dict(found) == expected, f"{name}: say which gate holds the new send"
