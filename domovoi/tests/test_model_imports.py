"""Which files may talk over the network at all (domovoi/model_place.py).

A file that imports an HTTP or model library is listed here with why. A new
one fails until someone says whether it can reach a model server, and if it
can, how the consent gate holds it. This reads the source: a library loaded
by name at run time, or a socket, is not seen.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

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
    "domovoi/webkit.py": "the dashboard's request types",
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

#: A model request's path, and the fields that carry words.
_SEND_PATH = re.compile(r"\}/(?:api/(?:chat|generate|embed|embeddings)|v1/(?:chat/completions|completions|embeddings))$")
_WORDS = {"messages", "prompt", "images"}


def _sources() -> dict[str, str]:
    return {
        path.relative_to(ROOT).as_posix(): path.read_text(encoding="utf-8")
        for base in ("domovoi", "web/backend") for path in (ROOT / base).rglob("*.py")
        if "tests" not in path.parts and ".venv" not in path.parts
    }


def _imports(source: str) -> bool:
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            names = [node.module or ""] + [f"{node.module}.{a.name}" for a in node.names]
        else:
            continue
        if any(n == lib or n.startswith(lib + ".") for n in names for lib in LIBRARIES):
            return True
    return False


def test_every_file_that_can_reach_the_network_is_listed() -> None:
    found = {name for name, source in _sources().items() if _imports(source)}
    listed = set(SENDS_WORDS) | set(NAMES_ONLY) | set(ELSEWHERE)
    assert found - listed == set(), "say here whether it reaches a model server, and how it is held"
    assert listed - found == set(), "no longer imports a network library: take it off the list"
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
