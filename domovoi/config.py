import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# The internet answer's gate (no cycle: egress never imports this module).
from domovoi import egress, remembered_settings

# .env lives next to config.py (in domovoi/), but `python -m
# domovoi.main` is typically run from the repo root, where
# pydantic-settings' default cwd-relative lookup wouldn't find it. Pin to
# an absolute path so settings load consistently regardless of cwd.
_ENV_FILE = Path(__file__).resolve().parent / ".env"

# The host address every per-room MPD container publishes its CONTROL
# port on. `mpd_provisioner` imports this rather than keeping its own
# copy, and `mpd_host` below is normalised to it, so the address the
# containers are BOUND to and the address every client DIALS are one
# value instead of two that can drift apart.
#
# It is an IPv4 literal deliberately. The publish is
# `-p 127.0.0.1:<port>:6600`, so nothing listens on ::1; a client that
# dials the dual-stack NAME "localhost" tries ::1 first, and on Windows
# that attempt times out (~2 s) instead of refusing. That is exactly how
# the dashboard's 1.5 s now-playing read came back "stop" for a room
# that was playing (F-046). The HTTP *stream* port is published on every IPv4
# interface on purpose — the satellites fetch it over the LAN.
MPD_CONTROL_BIND = "127.0.0.1"

# Host values that mean "this machine" but resolve to BOTH address
# families, or to IPv6 loopback alone. None of them can be relied on to
# reach an IPv4-loopback-only listener, so `mpd_host` is pinned to
# MPD_CONTROL_BIND when it is set to one of them.
_DUAL_STACK_LOOPBACK_NAMES = frozenset({
    "",
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "::1",
    "[::1]",
})

# The values of `ollama_qa_think`. "default" sends no `think` flag at all
# (the model's own default applies); "false" / "true" send it.
QA_THINK_CHOICES = ("default", "false", "true")

# The values of `memory_use` (1.6.0, domovoi/smart_memory.py), first =
# default: how long the voice models stay loaded in Ollama.
MEMORY_USE_CHOICES = ("smart", "always_ready", "lowest")
MEMORY_USE_LABELS = {
    "smart": "Smart (recommended)",
    "always_ready": "Always ready",
    "lowest": "Lowest memory",
}
_MEMORY_USE_ALIASES = {
    "always": "always_ready", "always-ready": "always_ready", "always ready": "always_ready",
    "ready": "always_ready", "full": "always_ready",
    "low": "lowest", "lowest-memory": "lowest", "lowest_memory": "lowest",
    "lowest memory": "lowest", "light": "lowest", "minimal": "lowest",
    "auto": "smart", "default": "smart", "balanced": "smart",
}


def normalize_memory_use(value: object) -> str:
    """One of :data:`MEMORY_USE_CHOICES`; never fatal. Blank, or a value
    that is none of them, reads as the default ("smart")."""
    text = str(value if value is not None else "").strip().lower()
    if text in MEMORY_USE_CHOICES:
        return text
    if text in _MEMORY_USE_ALIASES:
        return _MEMORY_USE_ALIASES[text]
    if text:
        logging.getLogger(__name__).warning(
            "MEMORY_USE=%r is not one of %s; using smart", value, ", ".join(MEMORY_USE_CHOICES))
    return MEMORY_USE_CHOICES[0]


# The values of `home_problems_visibility`, first = default. See the field.
HOME_PROBLEMS_VISIBILITY_CHOICES = ("everyone", "summary", "admins")
# What an admin plausibly MEANT by a value that isn't one of those — read
# as the choice it names, never as the most open one.
HOME_PROBLEMS_VISIBILITY_ALIASES = {
    "admin": "admins", "admin-only": "admins", "admin_only": "admins", "admin only": "admins",
    "admins-only": "admins", "admins_only": "admins", "admins only": "admins",
    "none": "admins", "nobody": "admins", "nothing": "admins", "off": "admins",
    "summary-only": "summary", "summary_only": "summary", "summary only": "summary",
    "all": "everyone", "everybody": "everyone",
}
# Anything else falls back HERE, not to the default: an admin who wrote
# something in .env meant to change it, and the likely change is quieter.
HOME_PROBLEMS_VISIBILITY_UNKNOWN = "summary"

# The admin idle timeout (2026-11-16): an admin session ends this many
# minutes after its last admin ACTION — a change made as admin. Pages that
# poll, sockets and reloads never count (domovoi/admin_auth.py,
# is_admin_activity). A constant, not a setting: the dashboard says it in
# words ("signs out after 1 hour idle").
ADMIN_IDLE_TIMEOUT_MIN = 60

# `admin_reload_window_min`: the default (the owner's 60 minutes) and the
# cap, which domovoi/admin_auth.py also applies to the value the web reads
# off the core's snapshot. The cap is the idle timeout: a reload can't keep
# a session the idle rule has already ended.
ADMIN_RELOAD_WINDOW_DEFAULT_MIN = 60
ADMIN_RELOAD_WINDOW_MAX_MIN = ADMIN_IDLE_TIMEOUT_MIN

# The noise-cleanup experiment's modes (``stt_denoise``, domovoi/stt_denoise.py).
# Anything else stored (``rnnoise``, offered before the A/B dropped it)
# reads as "off".
STT_DENOISE_MODES = ("off", "spectral")
STT_DENOISE_LABELS = {
    "off": "Off (as captured)",
    "spectral": "Spectral filter",
}

# `voice_history_keep` (owner, 2026-10-17): how long what people say to
# Domovoi is kept. The values are days, or "forever"; second = default.
# The dashboard shows them with VOICE_HISTORY_KEEP_LABELS. See the field
# and domovoi/voice_history.py.
VOICE_HISTORY_KEEP_CHOICES = ("30", "90", "365", "forever")
VOICE_HISTORY_KEEP_DEFAULT = "90"
VOICE_HISTORY_KEEP_LABELS = {
    "30": "30 days", "90": "90 days", "365": "1 year", "forever": "Forever",
}
# Spellings that can only mean "keep it". "never", "none" and "off" are
# not here: they could as well mean "keep none", so they are unreadable
# (which, like any unreadable value, deletes nothing).
_VOICE_HISTORY_KEEP_FOREVER = frozenset({
    "forever", "always", "keep", "unlimited", "infinite", "0",
})
# The unreadable values already logged (normalize runs on every read).
_VOICE_HISTORY_KEEP_WARNED: set[str] = set()

_log = logging.getLogger(__name__)


def normalize_voice_history_keep(value: object) -> str:
    """One of :data:`VOICE_HISTORY_KEEP_CHOICES` for a raw setting value.

    Never fatal (a typo in .env must not take the voice service down), and
    never SHORTER than asked, because this setting deletes: a whole number
    of days rounds UP to the next choice (45 keeps 90 days; 0 or less, or
    more than a year, keeps everything), "1 year" / "1y" / "year" read as
    365, "90d" as 90, and the words that can only mean "keep it" as
    forever. Blank is the default. Anything else ("6 months", "2y", a typo
    of forever, "never") is unreadable, and an unreadable value deletes
    nothing: it reads as forever, and the log says so once (review
    2026-10-17, N-V5)."""
    text = str(value if value is not None else "").strip().lower()
    if not text:
        return VOICE_HISTORY_KEEP_DEFAULT
    if text in VOICE_HISTORY_KEEP_CHOICES:
        return text
    if text in _VOICE_HISTORY_KEEP_FOREVER:
        return "forever"
    compact = text.replace(" ", "").replace("_", "")
    if compact.replace("-", "") in ("1y", "1year", "year", "oneyear", "12months"):
        return "365"
    for suffix in ("days", "day", "d"):
        if compact.endswith(suffix) and compact[: -len(suffix)].isdigit():
            compact = compact[: -len(suffix)]
            break
    if compact.lstrip("-").isdigit():
        days = int(compact)
        if days <= 0 or days > 365:
            meant = "forever"
        else:
            meant = next(c for c in ("30", "90", "365") if days <= int(c))
        if meant != compact and text not in _VOICE_HISTORY_KEEP_WARNED:
            _VOICE_HISTORY_KEEP_WARNED.add(text)
            _log.warning("VOICE_HISTORY_KEEP=%r read as %r (the choices: %s)",
                         value, meant, ", ".join(VOICE_HISTORY_KEEP_CHOICES))
        return meant
    if text not in _VOICE_HISTORY_KEEP_WARNED:
        _VOICE_HISTORY_KEEP_WARNED.add(text)
        _log.warning("VOICE_HISTORY_KEEP=%r is not one of %s; keeping everything (forever) "
                     "until it is", value, ", ".join(VOICE_HISTORY_KEEP_CHOICES))
    return "forever"


def voice_history_keep_days(value: object) -> int | None:
    """The number of days ``value`` keeps, or None for forever."""
    keep = normalize_voice_history_keep(value)
    return None if keep == "forever" else int(keep)


# `music_listens_keep` (Up next P1, 2026-11-12): how long the listening
# history (music_listens, V051) is kept. Days, or "off" = don't keep any:
# nothing new is recorded and what is kept is deleted. The default is the
# longest choice. See domovoi/music_listens.py.
MUSIC_LISTENS_KEEP_CHOICES = ("off", "90", "365")
MUSIC_LISTENS_KEEP_DEFAULT = "365"
MUSIC_LISTENS_KEEP_LABELS = {"off": "Don't keep", "90": "90 days", "365": "1 year"}
# The only spellings that turn it off. Anything unreadable keeps the most
# (365): this setting deletes, so a typo must never delete more than asked.
_MUSIC_LISTENS_KEEP_OFF = frozenset({"off", "don't keep", "dont keep", "dont-keep", "none", "no"})
_MUSIC_LISTENS_KEEP_WARNED: set[str] = set()


def normalize_music_listens_keep(value: object) -> str:
    """One of :data:`MUSIC_LISTENS_KEEP_CHOICES` for a raw setting value.

    Never fatal, and never shorter than asked: blank is the default, a
    whole number of days rounds UP to the next choice (30 keeps 90; more
    than 90 keeps a year; 0 or less, or more than a year, keeps a year,
    because 0 can as well mean "no limit" as "nothing"), and only the
    spellings in ``_MUSIC_LISTENS_KEEP_OFF`` mean "don't keep". Anything
    else keeps a year, and the log says so once."""
    text = str(value if value is not None else "").strip().lower()
    if not text:
        return MUSIC_LISTENS_KEEP_DEFAULT
    if text in MUSIC_LISTENS_KEEP_CHOICES:
        return text
    if text in _MUSIC_LISTENS_KEEP_OFF:
        return "off"
    compact = text.replace(" ", "").replace("_", "")
    for suffix in ("days", "day", "d"):
        if compact.endswith(suffix) and compact[: -len(suffix)].isdigit():
            compact = compact[: -len(suffix)]
            break
    if compact in ("1y", "1year", "year", "12months"):
        return "365"
    if compact.lstrip("-").isdigit():
        days = int(compact)
        meant = "90" if 0 < days <= 90 else "365"
        if text not in _MUSIC_LISTENS_KEEP_WARNED and meant != compact:
            _MUSIC_LISTENS_KEEP_WARNED.add(text)
            _log.warning("MUSIC_LISTENS_KEEP=%r read as %r (the choices: %s)",
                         value, meant, ", ".join(MUSIC_LISTENS_KEEP_CHOICES))
        return meant
    if text not in _MUSIC_LISTENS_KEEP_WARNED:
        _MUSIC_LISTENS_KEEP_WARNED.add(text)
        _log.warning("MUSIC_LISTENS_KEEP=%r is not one of %s; keeping a year until it is",
                     value, ", ".join(MUSIC_LISTENS_KEEP_CHOICES))
    return MUSIC_LISTENS_KEEP_DEFAULT


def music_listens_keep_days(value: object) -> int | None:
    """The days ``value`` keeps, or None for "off" (keep nothing)."""
    keep = normalize_music_listens_keep(value)
    return None if keep == "off" else int(keep)


def normalize_think_setting(value: object) -> str:
    """One of :data:`QA_THINK_CHOICES` for a raw setting value: a bool, the
    usual boolean spellings in any case, or blank / "auto" / "none" for
    "default". Anything else raises ``ValueError``."""
    if value is None:
        return "default"
    if isinstance(value, bool):
        return "true" if value else "false"
    text = str(value).strip().lower()
    if text in ("", "default", "auto", "none"):
        return "default"
    if text in ("true", "1", "yes", "on"):
        return "true"
    if text in ("false", "0", "no", "off"):
        return "false"
    raise ValueError(f"expected default, true or false, got {value!r}")


# ─── The internet answer: what each answer turns on ───────────────────────
#
# INTERNET_ACCESS (always | sometimes | never; unset = today's behaviour)
# only sets DEFAULTS. Each row below is a setting whose default follows the
# answer; a value set by hand — in the process environment, in .env, or by
# a dashboard save (which writes .env) — always wins, and an unanswered box
# keeps every field's own default. The gate half of "never" (no probe dial,
# every outbound path refused) is domovoi/egress.py, not this table.
#
# Deliberately NOT here:
#   * NEWS_AUTO_FETCH — topic news stays a personal opt-in on every answer;
#   * SearXNG — a container, not a setting: started or stopped when the
#     answer is saved.


@dataclass(frozen=True)
class ProfileDefault:
    """One setting whose default follows the internet answer."""

    name: str                                   # Settings field
    label: str                                  # how Settings → Privacy → Internet names it
    always: object
    sometimes: object
    never: object
    applies: Literal["live", "restart"]         # live = read per tick/call; restart = read at boot
    # "enricher_provider": a True default needs an ACOUSTID_API_KEY or
    # shazamio installed (shazam_installed()); otherwise the default is
    # False — without either, the enricher has nothing to ask.
    requires: Literal["", "enricher_provider"] = ""


PROFILE_DEFAULTS: tuple[ProfileDefault, ...] = (
    ProfileDefault("news_enabled", "Daily news briefing", True, True, False, "restart"),
    ProfileDefault("music_alias_fetch_enabled", "Find artists by the names people say (MusicBrainz)", True, True, False, "live"),
    ProfileDefault("podcast_feed_poller_enabled", "Automatic podcast downloads", True, False, False, "restart"),
    ProfileDefault("library_enricher_enabled", "Song recognition (AcoustID / Shazam)", True, True, False, "restart", requires="enricher_provider"),
    ProfileDefault("seed_voice_catalog", "Extra voices at startup", False, False, False, "restart"),
    ProfileDefault("lyrics_lrclib_enabled", "Synced lyrics (LRCLIB)", True, True, False, "live"),
    ProfileDefault("lyrics_write_lrc", "Save lyrics as .lrc files", True, True, False, "live"),
    # Up next P7 (2026-11-14). Similar artists: the owner's decision of
    # 2026-11-12, on under Yes only. Song popularity: its own switch, and
    # Sometimes behaves like the other small catalogue lookups (alias
    # fetch, LRCLIB): on, because it is a few dozen tiny requests a month.
    ProfileDefault("music_similar_artists_enabled", "Similar artists (ListenBrainz)", True, False, False, "live"),
    ProfileDefault("music_popularity_enabled", "Song popularity (ListenBrainz)", True, True, False, "live"),
    ProfileDefault("library_cover_art_enabled", "Cover art from the Cover Art Archive", True, True, False, "live"),
)
PROFILE_FIELD_NAMES: frozenset[str] = frozenset(pd.name for pd in PROFILE_DEFAULTS)
PROFILE_BY_NAME: dict[str, ProfileDefault] = {pd.name: pd for pd in PROFILE_DEFAULTS}

# What Settings → Privacy → Internet says a `requires` condition needs (never the key).
PROFILE_CONDITIONS: dict[str, str] = {
    "enricher_provider": "needs an AcoustID key or the Shazam add-on",
}
# The settings a `requires` condition reads: saving one of them can change
# what a follower's next boot will be (domovoi.internet_profile
# restart_followers_of).
PROFILE_CONDITION_INPUTS: dict[str, tuple[str, ...]] = {
    "enricher_provider": ("acoustid_api_key",),
}


def shazam_installed() -> bool:
    """Whether the optional ``shazamio`` add-on is importable (without
    importing it — it pulls in a large dependency tree)."""
    import importlib.util

    try:
        return importlib.util.find_spec("shazamio") is not None
    except (ImportError, ValueError):
        return False


def profile_condition_met(pd: ProfileDefault, s: object) -> bool | None:
    """Whether ``pd``'s ``requires`` condition holds for settings ``s``;
    None when the row has no condition."""
    if pd.requires == "enricher_provider":
        key = str(getattr(s, "acoustid_api_key", "") or "").strip()
        return bool(key) or shazam_installed()
    return None


def profile_value(pd: ProfileDefault, answer: str, s: object) -> object | None:
    """The default ``pd`` takes under ``answer`` for settings ``s``: None
    when the answer is unset (the field keeps its own default), else the
    row's value for that answer with its ``requires`` condition applied."""
    answer = egress.normalize_policy(answer)
    if not answer:
        return None
    value = getattr(pd, answer)
    if value is True and pd.requires and not profile_condition_met(pd, s):
        return False
    return value


class Settings(BaseSettings):
    # "utf-8-sig": a byte-order mark would otherwise hide the first line.
    model_config = SettingsConfigDict(env_file=str(_ENV_FILE), env_file_encoding="utf-8-sig", extra="ignore")

    # Extra host names this server answers to, comma-separated (e.g.
    # "domovoi.example.net,domovoi.tailnet.ts.net"). Both processes refuse
    # a request whose Host header is not a LAN name — a private/loopback
    # IP, a single-label name, or something under .local/.lan/.home.arpa/
    # .internal — because a public name pointed at this box is how a
    # remote page reads a LAN device through the victim's browser. Leave
    # empty unless you reach Domovoi through a name of your own; a name
    # listed here is also accepted as a browser Origin.
    trusted_hosts: str = ""

    # Endpoints the server may fetch even though they sit in an address
    # range it otherwise refuses (loopback, link-local, RFC 1918, CGNAT,
    # ULA). Comma-separated, each entry a bare host or host:port —
    # "127.0.0.1:6391", "fixtures.example.com", "[::1]:8080". EMPTY BY
    # DEFAULT, and that is the setting for every normal install: the
    # outbound gate (domovoi/net_safety.py) exists because a URL somebody
    # else picked must never be able to make this box read its own admin
    # API, a neighbour's printer or a cloud metadata endpoint. Set it only
    # for a service you host yourself and deliberately want fetched — a
    # LAN feed mirror, or a test harness serving its own fixtures.
    #
    # Matched against the host AS WRITTEN IN THE URL (never against what a
    # name resolves to, which would let any attacker-chosen name that
    # resolves to 127.0.0.1 through the hole you opened for 127.0.0.1),
    # exactly, after lower-casing — no wildcards, no subdomains, no
    # substrings. The port compared is the URL's, or 80/443 by scheme; an
    # entry naming a port permits ONLY that port, and an entry with no
    # port permits every port on that host. Server configuration only:
    # it is not in the dashboard's editable-settings registry, so no
    # request can add an entry.
    outbound_allow_hosts: str = ""

    # The largest request body either process will READ on a route that
    # is not an upload (uploads have their own, much larger ceilings in
    # domovoi/transport_guard.py). A body over this is refused with 413
    # before it is buffered — FastAPI reads the whole thing into memory
    # before validation, so without a cap one request decides how much
    # memory the process uses. 1 MiB is already generous for a spoken
    # sentence, a room name and a handful of config keys.
    max_request_bytes: int = 1024 * 1024
    # Ceiling on concurrent connections per process, passed to uvicorn as
    # --limit-concurrency. Over it, uvicorn answers 503 instead of
    # accepting work it has no memory for: every satellite WebSocket
    # holds an utterance buffer and a frame buffer for as long as it is
    # open. Sized for a household, not a crowd.
    max_concurrent_connections: int = 128

    # Host port 6432, not 5432 — the compose file publishes the Domovoi
    # Postgres on 6432 so it can coexist with any other Postgres already
    # bound to the default port on the same machine.
    database_url: str = "postgresql+asyncpg://domovoi:domovoi@localhost:6432/domovoi"
    ollama_url: str = "http://localhost:11434"
    # Which server answers (domovoi/llm_endpoint.py): "ollama" (ollama_url,
    # the default) or "openai", any server speaking the OpenAI API. These
    # llm_* values are read live from .env by domovoi/llm_endpoint.py and
    # written only by Settings -> Chat & AI -> Models (an admin), never by
    # the general settings save.
    llm_kind: str = "ollama"
    llm_openai_url: str = ""
    llm_api_key: str = ""
    llm_openai_model: str = ""
    llm_openai_tool_model: str = ""      # blank: llm_openai_model
    llm_openai_vision_model: str = ""    # blank: pictures aren't read
    llm_plain_http_ok: str = ""          # the address an admin allowed plain http for
    llm_internet_ok: str = ""            # the address an admin agreed to use over the internet
    ollama_model: str = "llama3.2:3b"         # QA / conversational — fast, cheap
    ollama_tool_model: str = "qwen2.5:14b"    # tool-call routing — needs strong schema adherence
    # Whether the tool-routing model is allowed to "think" (emit reasoning
    # tokens) before answering. OFF by default: routing is the latency-critical
    # step of every non-fast-path turn, and a router that reasons first adds
    # that cost to every command — painful on a CPU host (docs/CPU_HOST.md).
    # Ollama ignores this for models with no thinking mode, and Domovoi drops
    # the flag automatically when the installed ollama client is too old to
    # accept it, so leaving it False is always safe. Turn it ON only if you
    # have GPU headroom and find your model routes materially better with it.
    ollama_tool_think: bool = False
    # The same flag for the Q&A model's calls (answers, streamed answers,
    # the uncertainty check, subject and memory extraction). Unlike the
    # router's it defaults to NOT sending anything — "default" — which is
    # how every QA call has always gone out, so the model's own default
    # applies (a hybrid model such as qwen3 then reasons before each
    # answer). "false" stops a hybrid QA model from reasoning first, which
    # is what a CPU host wants; "true" asks for it. Sent and degraded
    # exactly like ollama_tool_think: omitted when the installed client
    # can't take it, dropped for good if the server rejects it.
    ollama_qa_think: str = "default"

    @field_validator("ollama_qa_think", mode="before")
    @classmethod
    def _spell_qa_think_one_way(cls, value: object) -> str:
        """Read the usual boolean spellings (``OLLAMA_QA_THINK=false``,
        ``0``, ``off``) as "false"/"true", and blank as "default", so the
        value the client and the dashboard see is always one of three."""
        return normalize_think_setting(value)

    # Context window (Ollama's options.num_ctx) for the Q&A calls above plus
    # the dashboard's text chat, and separately for the tool-routing call.
    # 8192 by default (owner, 2026-12-03), sent on every call: left to the
    # server, a newer Ollama picks the window from the machine's total
    # graphics memory (32768 on a 24-48 GB house), so each voice model held
    # a 32k cache, the router and the Q&A model couldn't both stay loaded,
    # and nearly every turn was a cold load ("Just a moment, I'm getting
    # ready."). 8192 also fits the router's prompt, which carries every
    # handler's tool schema (~3.4k tokens before plugins, ~3.9k with the
    # sibling plugins) plus its reply. 0 = don't send it (the Ollama
    # server's default governs), for anyone who sets that on purpose. A
    # value saved in .env (the dashboard writes only what was changed) is
    # kept; an install that never set one gets 8192. A bigger window costs
    # memory for as long as the model stays loaded, and Ollama reloads a
    # model whose num_ctx changes, so when one model serves both roles the
    # two settings must match or every switch between routing and
    # answering reloads it: the defaults are the same.
    ollama_num_ctx: int = 8192
    ollama_tool_num_ctx: int = 8192

    # Context window for the text chat's calls that carry pictures (the
    # vision model's). A picture costs ~1.1k tokens at the 1280 px long edge
    # the chat shrinks it to, so four in one message (the chat's cap) don't
    # fit Ollama's usual 4096: it refuses the request (HTTP 400 "exceeds the
    # available context size", measured 2026-10-12). 0 = the same as
    # ollama_num_ctx (use it when one model is both the vision and the Q&A
    # model, or Ollama reloads it whenever the window changes).
    ollama_vision_num_ctx: int = 8192

    # The longest reply the text chat asks for (Ollama's num_predict), for
    # typed messages and pictures alike. Without a cap a model that falls
    # into a loop writes until the context window is full: qwen3-vl 2B did,
    # once, on 2026-10-17 ("I am here. I am at work." to 8192 tokens). 2048
    # tokens is ~1,500 words, room for any real answer; a reply that reaches
    # it ends with "..." and a note saying it was stopped. A call with
    # pictures keeps this much of its window free for the reply. 0 = no cap.
    ollama_chat_num_predict: int = 2048

    @field_validator(
        "ollama_num_ctx", "ollama_tool_num_ctx", "ollama_vision_num_ctx", "ollama_chat_num_predict",
        mode="before",
    )
    @classmethod
    def _blank_num_ctx_is_unset(cls, value: object) -> object:
        """A blank ``OLLAMA_NUM_CTX=`` means "don't send it", the same as 0
        (as a blank OLLAMA_KEEP_ALIVE does), rather than an int parse error
        that stops the server from booting."""
        if isinstance(value, str) and not value.strip():
            return 0
        return value

    # Vision-capable model for the text-chat surface: any chat message that
    # carries images is answered by this model instead of ollama_model.
    # The default suits a box without a GPU (owner decision 2026-10-12, from
    # a CPU benchmark of ten vision models): Qwen3-VL 2B Instruct,
    # Apache-2.0, a 1.9 GB download and ~3.2 GB in memory, and it reads
    # screenshots, receipts and charts well at the 1280 px the chat sends.
    # The exact -instruct tag, never a bare one: the bare qwen3-vl tags are
    # the thinking builds. On a box with an NVIDIA GPU, pick qwen2.5vl:7b
    # (Settings → Chat & AI → Models, the Vision row; minutes per picture on a CPU).
    # scripts/linux/provision.sh writes its tier's pin here and pulls it.
    ollama_vision_model: str = "qwen3-vl:2b-instruct-q4_K_M"
    # Per-request read timeout (seconds) for Ollama. A stalled Ollama (model
    # still loading, GPU wedged) must not pin a user-facing voice turn open
    # forever — this bounds the wait so the turn fails gracefully instead.
    ollama_timeout_sec: float = 120.0
    # "Memory use" (1.6.0, domovoi/smart_memory.py; Settings -> System ->
    # Health, admins only): how long the two voice models stay loaded.
    # "smart" (default): during the household's usual talking hours, learned
    # from voice history, and a short while after each answer otherwise;
    # "always_ready": ollama_keep_alive below on every call (the behaviour
    # before 1.6.0); "lowest": two minutes after each answer. Any other
    # value reads as "smart". Live: read at every model call.
    memory_use: str = MEMORY_USE_CHOICES[0]

    @field_validator("memory_use", mode="before")
    @classmethod
    def _memory_use_known(cls, value: object) -> str:
        return normalize_memory_use(value)

    # How long Ollama keeps a model loaded after its last request, sent as
    # ``keep_alive`` on every chat call. Since 1.6.0 this is the "Always
    # ready" value of ``memory_use`` (and the most any other choice holds a
    # model: Smart and Lowest memory never ask for longer than this). Ollama's own default is 5 minutes,
    # which on a CPU host (docs/CPU_HOST.md) means the tool router and QA
    # model unload between sporadic household questions and the next one
    # pays the full cold start — model load plus a ~3k-token tool-schema
    # prefill. Measured 2026-09-15 on an all-CPU AMD mini PC: 54 s cold vs
    # 4 s warm for the same question. Ollama duration syntax: "24h", "90m",
    # a bare number of seconds, "-1" for forever (until Ollama restarts),
    # "0" to unload right after each reply. Blank = don't send it, so the
    # Ollama server's own default (or OLLAMA_KEEP_ALIVE in its systemd
    # unit) governs. Same name and syntax as Ollama's server-side variable.
    # On a 24 GB host both default voice models fit resident together with
    # room to spare (llama3.2:3b ~3 GB + qwen3:8b ~6 GB at a 4-8k context);
    # a much bigger context window, or a third model such as the vision
    # one, is what makes Ollama evict one of them anyway.
    ollama_keep_alive: str = "24h"
    # The same for the tool-routing model alone. Blank = use
    # ollama_keep_alive. Ignored when one model serves both roles (Ollama
    # keeps a model for whatever the latest request asked).
    ollama_tool_keep_alive: str = ""
    # Load the tool-routing and Q&A models into Ollama at boot, and again
    # after a model / keep-alive / context-window change, in the
    # background — instead of on the first question, which then waits the
    # whole cold start (~54 s on an all-CPU host). Off = load on first use.
    ollama_warmup: bool = True
    # How many requests the house's Ollama answers at once
    # (domovoi/model_slots.py; docs/CPU_HOST.md, "Answers at once"):
    # "auto" decides from this box's free memory, processor cores and the
    # loaded models, checks again every few minutes, and restarts Domovoi's
    # own Ollama with a new number only while nothing is asking it
    # anything; "1", "2" or "3" fixes it. Voice turns go first either way.
    ollama_parallel: str = "auto"

    @field_validator("ollama_parallel", mode="before")
    @classmethod
    def _ollama_parallel_choice(cls, value: object) -> str:
        """One of auto, 1, 2, 3; anything else is auto (a typo in .env
        must not stop the server from booting)."""
        text = str(value if value is not None else "").strip().lower()
        if text in ("auto", "1", "2", "3"):
            return text
        if text:
            logging.getLogger(__name__).warning(
                "OLLAMA_PARALLEL=%r is not one of auto, 1, 2, 3; using auto", value)
        return "auto"
    # Read timeout (seconds) for a call to a model Ollama doesn't have
    # loaded yet: the load and the prompt prefill come before the first
    # byte, so the ordinary ollama_timeout_sec could cut a slow load off
    # and turn it into "the AI isn't answering". Only used when
    # /api/ps shows the model isn't loaded.
    ollama_load_timeout_sec: float = 300.0
    # When a spoken question has waited about 3 s (interim.INTERIM_AFTER_SEC)
    # with no word of the answer, say a short line on the satellite rather
    # than leaving the room silent: "Just a moment, I'm getting ready." when
    # the model wasn't loaded (Ollama's /api/ps), "One moment." otherwise.
    # Once per turn. The name is kept from when it was only the cold line.
    ollama_cold_start_notice: bool = True
    # 1.5.0, noisy rooms (owner answer Q8): the XVF3800 DSP preset a
    # satellite is put on when it reports the array's own settings
    # ("factory"). EMPTY on purpose: whether a preset helps, and which,
    # waits for the hour-long room test; until then nothing changes. A
    # name from domovoi/mic_dsp.PRESETS; anything else counts as unset.
    mic_dsp_default_preset: str = ""
    # The household's "AI features" switch (Settings → Chat & AI → Models; both
    # installers ask "Include AI chat and questions?"). Off: nothing asks
    # a language model — no questions, no Chat, no news summary, no
    # warm-up — while voice commands keep running on their fixed phrases,
    # with speech recognition, the voices and the wake word as they are.
    # Both processes read the live answer through domovoi/ai_features.py
    # (environment, then .env); this is the value the core read at boot.
    ai_features: bool = True
    searxng_url: str = "http://localhost:6888"
    # ── Looking things up (assistant plan part 5, W1; domovoi/lookup_web.py)
    # "Always allow internet" (Settings → Chat & AI → Search): off asks
    # before every lookup that leaves the house (the permission card); on
    # lets every chat look things up without asking. Starts off (owner
    # decision 2026-10-20). Internet "never" wins over it.
    lookup_always_allow: bool = False
    # The household's own order of lookup sources (slugs, first first;
    # empty = the core's: local, then public APIs, then the web).
    lookup_source_order: str = ""
    # "Use your own search": "" (this server's search helper), "searxng"
    # (lookup_own_searxng_url) or "brave" (lookup_brave_key). Replaces the
    # open-web source only; Wikipedia stays first among the internet ones.
    lookup_own_search: str = ""
    lookup_own_searxng_url: str = ""
    # A Brave Search API key (write-only, like the AcoustID key).
    lookup_brave_key: str = ""
    # Where the public APIs are (env only, never editable from the
    # dashboard; the tests point them at fakes).
    lookup_wikipedia_url: str = "https://en.wikipedia.org"
    lookup_brave_url: str = "https://api.search.brave.com"

    connectivity_probe_target: str = "1.1.1.1:443"
    connectivity_probe_interval_sec: float = 30.0
    connectivity_probe_timeout_sec: float = 2.0

    # The household's answer to "Will this box use the internet?":
    # "always", "sometimes" or "never"; empty = not answered yet, which is
    # exactly the behaviour every install had before the question existed
    # (the dashboard's Home page asks an admin once). It sets the DEFAULTS
    # of the online extras (PROFILE_DEFAULTS above) — a setting you set by
    # hand wins — and "never" also closes every outbound path: no
    # connectivity probe, no fetches beyond this network (domovoi/egress.py,
    # which both processes read the answer through). Changed in Settings →
    # Internet; docs/INTERNET.md explains the answers. Aliases (yes/no/
    # offline/metered…) are accepted; anything else reads as unanswered.
    internet_access: str = ""

    @field_validator("stt_denoise", mode="before")
    @classmethod
    def _stt_denoise_known(cls, v: object) -> str:
        """An unknown mode, such as ``rnnoise`` saved before it was
        dropped, reads as off."""
        mode = str(v or "").strip().lower()
        return mode if mode in STT_DENOISE_MODES else "off"

    @field_validator("internet_access", mode="before")
    @classmethod
    def _internet_access_known(cls, value: object) -> str:
        return egress.normalize_policy(value)

    bot_name: str = "Domovoi"
    log_level: str = "INFO"

    # Who sees the "needs attention" rows on the dashboard's Home page (a
    # household setting, admin-set). "everyone": a household member sees
    # the problems that explain what they notice — a room offline, speech
    # recognition off, a plugin that failed — each pointing at the page or
    # the admin that can fix it, and an admin sees every row. "summary":
    # household members see one neutral line ("something needs the admin's
    # attention"). "admins": only a signed-in admin sees any. An admin
    # always sees them all, and a device marked a shared screen shows the
    # summary line at most, whatever this says. Read by the dashboard only;
    # changes apply live (the web reads it through the core's snapshot). A
    # value that is none of the three reads as "summary" (see the validator).
    home_problems_visibility: str = HOME_PROBLEMS_VISIBILITY_CHOICES[0]

    @field_validator("home_problems_visibility", mode="before")
    @classmethod
    def _home_problems_visibility_known(cls, value: object) -> str:
        """Case and whitespace forgiven, and never fatal: this only decides
        what a web page shows, and a typo in .env must not take the voice
        service down with it. Empty is the default. A near miss ("admin",
        "admin-only", "none", "summary only", "all") reads as the choice
        it names. Anything else falls back to "summary" — NOT the default,
        which is the most open choice: someone who set it meant to change
        it — and the log says which value was refused."""
        text = str(value or "").strip().lower()
        if not text:
            return HOME_PROBLEMS_VISIBILITY_CHOICES[0]
        if text in HOME_PROBLEMS_VISIBILITY_CHOICES:
            return text
        meant = HOME_PROBLEMS_VISIBILITY_ALIASES.get(" ".join(text.split()))
        if meant:
            _log.warning("HOME_PROBLEMS_VISIBILITY=%r read as %r (the choices: %s)",
                         value, meant, ", ".join(HOME_PROBLEMS_VISIBILITY_CHOICES))
            return meant
        _log.warning("HOME_PROBLEMS_VISIBILITY=%r is not one of %s; using %r",
                     value, ", ".join(HOME_PROBLEMS_VISIBILITY_CHOICES),
                     HOME_PROBLEMS_VISIBILITY_UNKNOWN)
        return HOME_PROBLEMS_VISIBILITY_UNKNOWN

    # Guests on a playing room (owner decisions 2026-10-10): a phone or
    # browser holding NO household credential may read the queue of a room
    # that is playing (MPD play or pause, with a current song), add to it,
    # remove from it and reorder it, and pause / resume / skip / go back —
    # no clear or stop route, never remove the song playing now, never touch
    # an idle room, never start a room's player, and not at all once an
    # admin bans that guest (Settings -> Phones & browsers). The per-device queue
    # blocks still apply, and a guest's actions are throttled per address.
    # On by default, the owner's call. Off = a room's queue and transport
    # answer to the household device token or an admin only, as they did
    # from the October security round. Read per request by the core
    # (domovoi/guest_queue.py); the web hop reads the live value from the
    # core's snapshot. Editable live in Settings -> Advanced
    # (Security).
    guest_queue_editing: bool = True

    # How long, in minutes after the admin's last change in a browser, a
    # reload of the dashboard (or a new tab in that browser) stays signed
    # in as the admin — owner decision 2026-10-14, counted from the last
    # admin action since the idle timeout (2026-11-16; it used to count
    # from the sign-in). Within it the page takes its sign-in back from the
    # HttpOnly session cookie that browser holds (POST /api/auth/resume)
    # with no password prompt; after it, a reload is view only and "sign
    # in again" asks for the password. 0 = every reload is view only (the
    # behaviour before this setting). 0..ADMIN_IDLE_TIMEOUT_MIN (the
    # session itself ends then); anything else in .env reads as 0, closed,
    # or as the cap, and the log says so. Read by the web process, live,
    # through the core's snapshot. Editable in Settings -> Advanced
    # (Security).
    admin_reload_window_min: int = ADMIN_RELOAD_WINDOW_DEFAULT_MIN

    @field_validator("admin_reload_window_min", mode="before")
    @classmethod
    def _admin_reload_window_known(cls, value: object) -> int:
        """Never fatal (a typo in .env must not take the voice service
        down), and never WIDER than asked: a value that is not a whole
        number of minutes reads as 0 (resume off); one past the cap reads
        as the cap."""
        if value is None or (isinstance(value, str) and not value.strip()):
            return ADMIN_RELOAD_WINDOW_DEFAULT_MIN
        if isinstance(value, bool):
            minutes = None
        elif isinstance(value, int):
            minutes = value
        else:
            try:
                minutes = int(str(value).strip())
            except ValueError:
                minutes = None
        if minutes is None:
            _log.warning("ADMIN_RELOAD_WINDOW_MIN=%r is not a whole number of minutes; "
                         "using 0 (a reload is view only)", value)
            return 0
        if minutes < 0:
            _log.warning("ADMIN_RELOAD_WINDOW_MIN=%r is negative; using 0 (a reload is view only)",
                         value)
            return 0
        if minutes > ADMIN_RELOAD_WINDOW_MAX_MIN:
            _log.warning("ADMIN_RELOAD_WINDOW_MIN=%r is past the %d-minute cap; using %d",
                         value, ADMIN_RELOAD_WINDOW_MAX_MIN, ADMIN_RELOAD_WINDOW_MAX_MIN)
            return ADMIN_RELOAD_WINDOW_MAX_MIN
        return minutes

    # The port the core serves on (`python -m domovoi.main` runs uvicorn
    # there, on every interface). Not a dashboard setting: satellites,
    # phones, the web process and the installers all expect 6370. A second
    # core on one machine (a test or development run) sets CORE_PORT; the
    # URLs the core hands out for itself, such as the player relay a
    # room's music player fetches (domovoi/player_route.py), follow it.
    core_port: int = 6370

    @field_validator("core_port")
    @classmethod
    def _core_port_in_range(cls, v: int) -> int:
        if not 0 < v < 65536:
            raise ValueError(f"core_port must be 1-65535, got {v}")
        return v

    # ─── WebSocket keep-alives ─────────────────────────────────────────
    # Without periodic pings, a Pi's WS can go silently dead under flaky
    # wifi — the core believes the session is alive (it's still
    # in `active_sessions`) but writes vanish into a corpse socket.
    # 2026-05-10 broadcast bug traced to exactly that. uvicorn / the
    # `websockets` library on both ends handle ping/pong natively as long
    # as we tell uvicorn how often to ping; the Pi client responds with
    # zero code changes.
    #
    # 10s interval + 20s timeout means a dead WS surfaces as a
    # disconnect within ~30s, which then trips the receiver loop's
    # finally block and evicts the stale `active_sessions` entry.
    # The timeout was 5s until 2026-10-12: one pong delayed past 5s (a
    # Pi's radio dozing in power save, a busy AP, a retransmit or two)
    # dropped a perfectly live satellite, which then reconnected — the
    # churn the satellites' Wi-Fi fixes are about. 20s still reclaims a
    # dead socket well inside a minute; the satellite pings us too
    # (websockets' default 20s/20s), so either end notices.
    ws_ping_interval_sec: float = 10.0
    ws_ping_timeout_sec: float = 20.0

    # How long a stop (SIGTERM from systemd, Ctrl+C) may take, in three
    # nested bounds (domovoi/lifecycle.py). A stop that used to be SIGKILLed
    # after systemd's 90 s now takes about a second:
    #   * shutdown_grace_sec — uvicorn's timeout_graceful_shutdown: after
    #     every connection is told to close (satellites get a 1012 close and
    #     reconnect to the next process), requests and sockets still open
    #     this long are cancelled.
    #   * shutdown_teardown_sec — the lifespan teardown (plugins, workers,
    #     timer delivery, probe), step by step, in all.
    #   * shutdown_deadline_sec — counted from the signal: if the process is
    #     still here, it logs every thread's stack and exits. Keep it below
    #     the unit's TimeoutStopSec (docs/LINUX_HOST.md: 30), so the journal
    #     says what hung instead of showing a bare SIGKILL. 0 turns it off.
    shutdown_grace_sec: float = 5.0
    shutdown_teardown_sec: float = 10.0
    shutdown_deadline_sec: float = 20.0

    # The loop watchdog (domovoi/loop_watchdog.py; incident 2026-10-14,
    # when the core stopped answering and stayed that way, port open and
    # every satellite offline, until a power cycle a day and a half later).
    # A thread outside the event loop watches a heartbeat the loop beats
    # every couple of seconds, and every loop_watchdog_probe_interval_sec
    # sends a real `SELECT 1` through the normal session path. When the
    # loop has not run for loop_watchdog_stall_sec, or
    # loop_watchdog_probe_failures probes in a row got no answer within
    # loop_watchdog_probe_timeout_sec (a database that refuses at once is
    # down, which a restart can't fix, so that is only logged), it writes
    # every thread's stack to the journal and to
    # ~/.domovoi/logs/core-watchdog.log, then exits with status 70 so the
    # service manager starts the core again (the unit needs
    # Restart=on-failure or always; docs/LINUX_HOST.md). It watches only
    # the real server (`python -m domovoi.main`), from the end of startup
    # until a stop begins; a startup that hasn't finished after
    # loop_watchdog_startup_sec is treated the same way (0: no limit).
    # For five minutes after startup a frozen loop has 90 s and unanswered
    # probes don't count (loop_watchdog.SETTLE_SEC).
    # Under systemd it also keeps the unit's WatchdogSec= fed while all is
    # well. loop_watchdog_enabled=false turns all of it off.
    loop_watchdog_enabled: bool = True
    loop_watchdog_stall_sec: float = 30.0
    loop_watchdog_probe_interval_sec: float = 15.0
    loop_watchdog_probe_timeout_sec: float = 10.0
    loop_watchdog_probe_failures: int = 3
    loop_watchdog_startup_sec: float = 900.0

    # ─── The voice turn watchdog (domovoi/turn_watchdog.py) ─────────────
    # Incident 2026-11-09: speech recognition wedged and every room sat in
    # its "thinking" ring for good — no reply, no error, no history entry,
    # because nothing between the end of a request and its reply had a
    # time limit. These are those limits. On expiry the room hears a short
    # apology (or gets error + response_end when that can't be said), the
    # log names the room and the stage, the history entry says "no
    # answer", and the Health page's speech recognition row says so.
    #
    # Speech recognition for one request (the wait for the room's previous
    # decode, the decode itself, a speculative copy's result):
    # max(voice_stt_timeout_min_sec, voice_stt_timeout_audio_factor ×
    # the recording's length), never more than voice_stt_timeout_max_sec.
    # faster-whisper runs well under real time even on a CPU (a 7 s request
    # decodes in ~1-3 s on the slowest supported box), so three times the
    # recording is "something is wrong", not "slow". The max keeps the
    # whole stage, second hearing included, under the satellite's own
    # reply deadline (satellite `[listen] response_deadline_sec`, 75 s):
    # 40 s, plus an apology whose speech is capped at 10 s
    # (turn_watchdog.APOLOGY_TTS_SEC), is answered before the satellite
    # gives up.
    voice_stt_timeout_min_sec: float = 20.0
    voice_stt_timeout_audio_factor: float = 3.0
    voice_stt_timeout_max_sec: float = 40.0
    # Voice identification (who is speaking). Best-effort: on expiry the
    # turn goes on unidentified, as when it fails.
    voice_identify_timeout_sec: float = 10.0
    # The turn up to the start of routing (speech recognition, voice
    # identification, the chat-mode check). Once routing starts, the limit
    # moves to turn_watchdog.routing_cap() from then: ollama_load_timeout_sec
    # + 2 × ollama_timeout_sec + 30 s (570 s by default) — a cold model load
    # with no line said before it, then a tool-model call and the answer's
    # first sentence — so a slow but working model always answers, or fails
    # with its own error and fallback, first. Either is only the backstop
    # for a stage that never returns. The first reply frame (the reply, or
    # the interim "One moment." line) ends the limit; chat mode is
    # outside it (Letta has its own timeout).
    voice_reply_timeout_sec: float = 150.0
    # A speech worker busy on one call for this long is stuck: no decode or
    # voice embedding takes minutes. The Health page then says speech
    # recognition is stuck and to restart Domovoi.
    voice_speech_stuck_after_sec: float = 120.0
    # Automatic recovery: when speech recognition has been stuck this long
    # (every speech worker stuck; one stuck with nothing recognised in the
    # last half of that wait and a request timed out on it — also one wedged
    # room in a quiet house; or a background transcript stuck that long with
    # nothing recognised in the last half, no request needed), the loop
    # watchdog writes every thread's stack to its retained
    # log and asks for the dashboard's graceful restart; when that can't be
    # had it exits the core with status 70 for the service manager to start
    # again. Only under systemd (the shipped unit, also inside the Windows
    # installer's Linux system); never while a restart, an update or a
    # plugin install is under way; at most once an hour (then the Health
    # row carries it). 0 turns the automatic restart off.
    voice_speech_restart_after_sec: float = 600.0

    timer_watcher_interval_sec: float = 1.0

    # How often the routine scheduler (1.6.0, domovoi/routines/) looks for
    # a routine whose time has come. A routine due more than five minutes
    # ago (the house was off or asleep) is skipped and noted, never run
    # late (domovoi/routines/scheduler.py).
    routine_scheduler_interval_sec: float = 10.0

    # ─── Timers & reminders: house-wide delivery (V018) ────────────────
    # Every online satellite announces every timer and reminder, unless
    # its room turned on "Only reminders for this device"
    # (domovoi/timer_delivery.py). All four are read at use time ('hot').
    #
    # A satellite that connects or reconnects within this long after one
    # goes off still announces it; after a restart the window starts once
    # the server accepts satellites again.
    timer_offline_grace_sec: float = 120.0
    # How long an announcement holds back while a room expects a follow-up
    # answer, has just connected, or has just finished speaking. Replies,
    # captures, calls and wake-word recording are always waited out.
    timer_announce_busy_wait_sec: float = 45.0
    # A room still busy after this long is interrupted and told: a timer or
    # reminder is never skipped. A call never counts: the announcement is
    # said over it after a short wait of its own.
    timer_announce_max_wait_sec: float = 45.0
    # How long fired timers and reminders, and where they were heard, are
    # kept (timer_fires). Pruned hourly by the timer watcher.
    timer_fire_retention_days: int = 7

    # ─── Client stubs vs real implementations ───────────────────────────
    # When true, whisper/ollama/tts clients return deterministic fakes.
    # Tests set this to true so the suite runs without CUDA/Ollama/TTS deps.
    # The running app defaults to false — real clients load at startup.
    use_stubs: bool = False

    # ─── Whisper (faster-whisper on CUDA) ──────────────────────────────
    whisper_model: str = "large-v3"
    whisper_device: str = "cuda"
    # CTranslate2 compute type. "auto" follows the device: float16 on cuda,
    # int8 on cpu — so switching the device can't strand a GPU-only type on
    # a CPU (float16 on cpu doesn't load). An explicit value (int8, float16,
    # int8_float16, float32, ...) is used exactly as written.
    whisper_compute_type: str = "auto"
    # The rung the boot-time load drops to when the configured Whisper
    # can't load (no NVIDIA GPU, a model that won't fit, a compute type
    # the device can't run): this model on cpu at int8. small.en is the
    # tuned CPU-host choice (docs/CPU_HOST.md). If this fails too, the
    # core still boots — without speech recognition — and says why on the
    # dashboard's Models page instead of never starting.
    whisper_cpu_fallback_model: str = "small.en"
    # CPU threads Whisper transcribes with whenever it runs on cpu (the
    # configured model on whisper_device=cpu, or the cpu fallback above).
    # 0 = auto: one per PHYSICAL core. faster-whisper's own default is 4
    # whatever the machine, which left half of an 8-core server idle while
    # a person waited for every transcript. A number pins it (and, being
    # non-zero, overrides OMP_NUM_THREADS). Ignored on cuda.
    whisper_cpu_threads: int = 0
    # Short-window decoding: on an English-only (.en) model, a capture of
    # up to 9 s (every spoken command) is decoded on a 10 s window instead
    # of the 30 s one faster-whisper always pads to — the encoder does a
    # third of the work, so small.en on a CPU answers in about a quarter
    # of the time. Command accuracy: the same on clean TTS clips; on the
    # same clips made far-field (synthetic reverberation and noise) the
    # 10 s window changed about 1 command outcome in 10, net -11 to +5 of
    # 252 depending on the noise, so the second hearing below is on by
    # default. Validation on real recordings (the per-room opt-in command
    # captures) is pending. Longer captures, multilingual models, and any
    # short decode that comes back blank, unsure or failed use the 30 s
    # path as before. false = the 30 s path always. Applies on the next
    # transcription.
    whisper_short_window_enabled: bool = True
    # A hint to speech-to-text on voice commands (domovoi/stt_hints.py,
    # 1.6.0): a few command words, people's full names and room names,
    # so "Call Amber C." isn't heard as "Call and proceed.". Never on other
    # audio; a hint that comes back on silence is dropped. false = no hint.
    stt_name_hints_enabled: bool = True
    # Calls from away (1.6.0, domovoi/calls_away.py): an admin's switch for
    # the house ("Calls from away"); off answers every away call request
    # calls_away_off. Home calls are unaffected.
    calls_away_enabled: bool = True
    # The always-on away ringing link (Android's "Ring this phone when I'm
    # away") is closed after this many hours and the phone makes a fresh
    # handshake; a live call is never cut for it.
    calls_ring_link_max_age_h: float = 24.0
    # The second hearing: a short-window transcript that would go to the
    # tool router (no fast path, not a yes/no, not a plain question) is
    # decoded again on the 30 s path and that text is routed — it is
    # most often a command the short decode misheard, or one about to
    # spend seconds in the router anyway. Fast-path commands, plain
    # questions, questions about the world ("What is the capital of
    # France?") and requests for a joke or a story keep the short window's
    # speed. In the same far-field measurement it scored at or above both
    # windows in every condition (e.g. 205 against 202 for 30 s alone and
    # 191 for 10 s alone), at a second decode for 16-34% of command
    # captures. false = route the short-window text as it is.
    whisper_short_window_recheck: bool = True
    # 1.5.0, noisy rooms (owner answer Q9): noise cleanup on a command's
    # audio before Whisper hears it, an A/B experiment
    # (domovoi/stt_denoise.py). "off" (the default) | "spectral" (a
    # built-in Wiener filter). Never wake detection or voice ID. Any other
    # value (an old "rnnoise") reads as off. OFF until the XVF3800 room
    # test shows spectral helps (the synthetic A/B found it neutral).
    # Applies on the next transcription.
    stt_denoise: str = "off"
    # A speech-to-text service on another machine in the house, used
    # before this machine's own Whisper (domovoi/clients/whisper_remote.py):
    # on a Mac the core's VM has no GPU, and the Mac runs Whisper on its
    # graphics chip as a service of its own (mac-installer Phase 8a). The
    # base URL of a whisper.cpp server, e.g. http://host.lima.internal:6371.
    # Empty (the default) = off: every transcript is this machine's, exactly
    # as before. The local Whisper above still loads at boot and takes over
    # whenever the service doesn't answer; the Models page and the turn
    # records say which one heard each turn. Only an address on this
    # network is accepted, whatever the internet answer: household audio
    # never leaves the house. Takes effect after a restart.
    whisper_remote_url: str = ""
    # The model that service runs, as a label for the records (and the
    # short window: only an English-only .en model gets it, as locally).
    whisper_remote_model: str = "small.en"
    # The language the service decodes in ("en"; "auto" detects it).
    whisper_remote_language: str = "en"
    # How long one request may take before this machine's Whisper hears
    # the turn instead: this many seconds plus a quarter of the audio's
    # length. A connection that can't be opened fails after half a second.
    whisper_remote_timeout_sec: float = 2.0
    # After the service fails a request, every transcript stays local for
    # this many seconds before the service is tried again, so a stopped
    # service costs one wait, not one per turn.
    whisper_remote_retry_sec: float = 30.0
    # The household's switch for that service (Settings > Models, shown only
    # on a Mac that has it): false = this machine's own Whisper hears every
    # turn, the service is left alone. Applies on the next transcription.
    whisper_remote_enabled: bool = True
    # How often the core asks the service's /health in the background, so
    # the Health page follows it without waiting for a turn.
    whisper_remote_probe_sec: float = 30.0
    # The speech service shares its graphics chip with the household's
    # language models (a Mac: whisper.cpp and Ollama both on Metal; the Mac
    # install writes true, never blank). true = a turn that starts while
    # this core is waiting on a language-model answer is heard by this
    # machine's own Whisper instead, so speech never queues behind the
    # model on the shared chip; the choice is made once per turn
    # (domovoi/clients/whisper_remote.py, domovoi/llm_activity.py). false
    # (the default) = the service hears every turn it can, as before.
    whisper_remote_shares_gpu: bool = False
    # Speculative transcription (early endpointing, part A): start Whisper
    # at the first ~240 ms pause in a satellite's capture instead of after
    # its whole silence timeout, and use that transcript when no speech
    # came after it — decided by frame accounting, never by a guess, so a
    # turn hears exactly what it would have without it. Costs one extra
    # decode for each pause somebody talks past. Off = transcribe only
    # after utterance_end, as before. See domovoi/streaming.py.
    speculative_stt_enabled: bool = True
    # Early commit (early endpointing, part B): when the transcript taken
    # at a pause is a whole closed command (a fast path that opted in,
    # FastPath.early_commit), the core ends the satellite's capture itself
    # after a short hold instead of its whole silence timeout. Only
    # satellites that declare capture_control are ever ended early, so a
    # core update alone changes nothing until they upgrade. Whatever is
    # said after the hold is lost; see domovoi/early_commit.py. Works on
    # the speculative transcript, so it needs speculative_stt_enabled too.
    early_commit_enabled: bool = True
    # Tier B — phrases a pause can split (a timer or reminder duration,
    # "volume 40", the clock, every one-word command) — on the longer hold.
    # On because the owner chose it for the first release (2026-09-28);
    # false keeps early commit to the closed tier-A phrases.
    early_commit_tier_b: bool = True
    # The holds: the satellite's own detector must have heard this long of
    # silence since the last word. On a CPU-only server the decode itself
    # usually takes longer, so the effective hold is the decode time.
    early_commit_hold_a_ms: int = 350
    early_commit_hold_b_ms: int = 650

    # ─── Streaming fast lane (domovoi/fast_lane.py) ─────────────────────
    # A small streaming recognizer that reads a capture's frames while the
    # person is still talking and notices a complete closed command
    # ("pause the music") well before the satellite's silence timeout.
    # off (the default): nothing loads. shadow: it runs next to Whisper and
    # only LOGS what it would have done, plus whether Whisper agreed (the
    # fastlane_* keys on intents_log.timings); routing is untouched. Needs
    # the `fastlane` extra; the model downloads on first enable into
    # ~/.domovoi/models/fastlane/. Applies without a restart.
    fastlane_mode: str = "off"
    # Which pinned model (fast_lane.MODELS). Takes effect after a restart.
    fastlane_model: str = "nemo-fastconformer-en-80ms-int8"
    # CPU threads for the fast lane's ONE worker thread, shared by every
    # room. Takes effect after a restart.
    fastlane_cpu_threads: int = 1

    @field_validator("fastlane_mode", mode="before")
    @classmethod
    def _fastlane_mode_known(cls, value: object) -> str:
        """Never fatal, and never on by accident: case and whitespace are
        forgiven, blank is off, and anything that isn't a mode reads as off
        (the log says which value was refused)."""
        text = str(value or "").strip().lower()
        if text in ("", "off", "shadow"):
            return text or "off"
        _log.warning("FASTLANE_MODE=%r is not off or shadow; the fast lane stays off", value)
        return "off"

    # ─── TTS engine router (piper → system) ────────────────────────────
    # Preferred engine; the router falls through piper → system on
    # per-engine failure (or system → piper when `system` is preferred).
    # Every engine is local. The Microsoft Edge online voices were dropped
    # on 2026-10-12: a TTS_ENGINE=edge left in an old .env reads as piper.
    # Piper's voice model auto-downloads from Hugging Face once.
    tts_engine: str = "piper"                        # preferred engine
    # One of the three public-domain voices Domovoi offers (SHIPPED_VOICES in
    # domovoi/clients/tts.py): en_US-kristin-medium (the default since
    # 2026-10-12), en_US-norman-medium, en_US-ljspeech-medium. An install
    # still set to a voice Domovoi no longer offers, or still on Norman, the
    # old default, moves at boot (domovoi/voice_migration.py).
    tts_piper_voice: str = "en_US-kristin-medium"

    @field_validator("tts_engine", mode="before")
    @classmethod
    def _tts_engine_known(cls, value: object) -> str:
        """piper or system; the dropped edge (and anything unknown) is
        piper, with a log line."""
        text = str(value or "").strip().lower()
        if text in ("piper", "system"):
            return text
        if text:
            _log.warning("TTS_ENGINE=%r: Domovoi speaks with piper or system; using piper", value)
        return "piper"

    tts_speed: float = 1.0
    # Quiet hours (2026-10-25, owner request; domovoi/quiet_hours.py): between
    # these two clock times on the house's clock (the server's zone, the one
    # reminders use: domovoi/household_time.py) a room speaks no unprompted
    # announcement (a low battery, a printer problem, a voice that
    # finished downloading, a plugin's). Alarms, timers and reminders still ring; answers
    # and "say this in the kitchen" still speak. Each room may follow these,
    # keep its own hours, or turn them off (satellites.quiet_mode, V040).
    # "HH:MM", 24-hour; start after end crosses midnight. A value that is
    # not a clock time reads as the default, with a log line. Live: read at
    # each announcement.
    quiet_hours_enabled: bool = True
    # A short chime before an announcement or a broadcast speaks in a room
    # (domovoi/announce_chime.py), so people catch the first words.
    announce_chime_enabled: bool = True
    quiet_hours_start: str = "22:00"
    quiet_hours_end: str = "07:00"

    @field_validator("quiet_hours_start", "quiet_hours_end", mode="before")
    @classmethod
    def _quiet_clock_time(cls, value: object, info) -> str:  # noqa: ANN001 - pydantic ValidationInfo
        from domovoi.quiet_hours import normalize_clock

        default = "22:00" if info.field_name == "quiet_hours_start" else "07:00"
        out = normalize_clock(value)
        if out is None:
            if value not in (None, ""):
                _log.warning("%s=%r is not a clock time (HH:MM); using %s",
                             info.field_name.upper(), value, default)
            return default
        return out
    # Wall-clock cap on the `system` engine's subprocess (espeak-ng / say on
    # non-Windows; the Windows SAPI path is in-process and unaffected). This
    # is the last rung of the fallback chain, so a wedged binary must not
    # hold a voice turn open — fail fast and let the turn end silently.
    tts_system_timeout_sec: float = 10.0
    # Where uploaded Piper voice models (.onnx + .onnx.json) live. Reuses
    # the cache dir tts.py already downloads HF Piper voices into, so an
    # uploaded model and an auto-downloaded one sit side by side.
    voice_models_dir: str = str(Path.home() / ".domovoi" / "piper_voices")
    # Where the core renders per-voice greeting/canned clips and
    # serves them from over /v1/sounds/. A runtime artifact dir (one MP3 per
    # greeting × voice — thousands with the full catalog), NOT source: kept
    # out of the repo's satellite/ tree. Satellites pull from here over HTTP
    # into their own ~/.domovoi/sounds/ cache, so the path is server-private.
    sounds_dir: str = str(Path.home() / ".domovoi" / "sounds")
    # Root of the git clone (the working tree the core runs from).
    # domovoi/ is parents[0], the repo root is parents[1]. Used by the
    # satellite-code channel (serves satellite/ files for in-field upgrades)
    # and git_version.py (version label + behind/ahead checks run with this
    # as cwd).
    repo_dir: str = str(Path(__file__).resolve().parents[1])
    # Where a dashboard pull records the SHA to roll back to (`prev_sha`).
    # The Linux update unit (scripts/linux/apply-update.sh, run as root by
    # domovoi-update.service) reads it before its first run; afterwards it
    # keeps its own record. See docs/LINUX_HOST.md "Updates from the
    # dashboard".
    update_state_dir: str = str(Path.home() / ".domovoi" / "update")
    # The update unit's last result, written as root and read-only here.
    # GET /v1/admin/version serves it as `last_update`. A host without the
    # unit simply has no file, and the field is null.
    update_result_file: str = "/var/lib/domovoi-update/last-result.json"
    # What kind of machine this is: auto | linux | wsl | windows | darwin |
    # mac. "auto" reads the kernel (domovoi/host_kind.py), and inside the
    # Mac installer's VM the Mac helper's root-written record; it is right
    # on every normal install. Inside WSL and the Mac VM the dashboard
    # explains that USB satellite adoption and writing a card aren't
    # available, because neither sees removable drives. Set it only if
    # detection gets your host wrong.
    domovoi_host_kind: str = "auto"
    # The server's name on the home network (domovoi/lan_name/): the label
    # without ".local". The default "domovoi" moves to domovoi2, domovoi3 ...
    # when another device already answers to it; a name set here (Settings
    # → System → About & updates) is never changed, only reported taken.
    # Checked by domovoi/lan_name/names.py; an invalid value means the
    # default. Who announces it: the core on Linux, DomovoiHost on the
    # Windows install (request/report files).
    lan_name: str = "domovoi"
    # False: announce no name (a goodbye goes out for the one held).
    lan_name_enabled: bool = True
    # How long a satellite gets to reconnect after an upgrade+self-restart
    # before its on-Pi watchdog rolls back to the pre-upgrade tarball. Bounds
    # the window an import-clean-but-behaviourally-broken upgrade can wedge a
    # satellite before it self-heals.
    satellite_upgrade_reconnect_timeout_sec: int = 90
    # ─── Satellite pairing tokens (WS auth, V002) ──────────────────────
    # False is lenient trust-on-first-use: the FIRST satellite to present a
    # pairing token for a room claims it (a `satellite_pairings` row is
    # written with the token's sha256); thereafter that room's WS `hello`
    # must carry the matching token or the connection is refused. A room
    # that has never paired still accepts a tokenless `hello`
    # (older/unpaired satellite), which can then talk only to itself: it
    # cannot start a drop-in or an announcement in another room.
    #
    # True (the default) requires pairing for EVERY room: a tokenless
    # hello is refused, and the first pairing for an unpaired room is
    # PARKED for a human to approve by the satellite's six-digit code,
    # whether or not the device volunteers a token or a code (CORE-9).
    #
    # CORE-11: the FIELD default is strict too, not only the .env a fresh
    # install bootstraps (domovoi/.env.example still writes the line, so a
    # new household's file says so out loud). Lenient used to be the field
    # default so that an upgrade would not refuse a fleet that predates
    # pairing, but that left every install whose .env lacked the line
    # open to a tokenless LAN client calling itself a new room and using
    # the whole household surface, a live drop-in included. A room that
    # already paired is unaffected; a satellite with a token but no
    # pairing row parks for approval once. False is still honoured when
    # the household sets it, and the core says so at every boot.
    satellite_pairing_strict: bool = True
    # How long a freshly-connected /v1/stream socket gets to send its `hello`
    # before the server closes it. NOTHING about a room exists until a hello
    # has passed the pairing check — no MPD provisioning, no active_sessions
    # entry, no `ready` — so a bare connect from any LAN host (a port scan,
    # a probe with the wrong path, a client that hangs after the WS upgrade)
    # never creates a room. Real satellites send hello immediately after
    # the upgrade, so a few seconds is generous.
    satellite_hello_timeout_sec: float = 5.0
    # USB satellite adoption: the web backend scans removable volumes for
    # unprovisioned satellites presenting a DOMOVOI-SET gadget drive and
    # surfaces them as pending on the Satellites page. Kill switch below.
    # The advertise URL is what the adopt flow writes into the device:
    # "auto" (the default; blank means the same) derives ws://<lan-ip>:6370
    # at adopt time (domovoi/lan_address.py); any other value overrides
    # it (set one when the server has several NICs and the autodetected
    # address is the wrong one).
    satellite_adoption_enabled: bool = True
    satellite_adoption_advertise_url: str = "auto"
    # Old computers (USB stick, domovoi/usb_stick/): whether a room stick
    # made from now on may set the computer up over Wi-Fi (Debian's own
    # "which network / password" questions in the installer). Off: the
    # stick needs a network cable and says so before anything is erased
    # (owner decision 2026-10-15: a cable first; Wi-Fi once a real laptop
    # has passed the test). Read when a stick is prepared.
    usb_stick_wifi: bool = False
    # On startup, pre-populate the voices registry with the three
    # public-domain Piper voices (domovoi/voice_catalog.py), so they're
    # available to list/sample/switch without manual registration.
    # Idempotent by name. NOTE: the next boot after enabling this renders
    # each registered voice's greeting clips — a slow, one-time boot (the
    # Piper models download). Turn off once you've curated the list so
    # deleted voices don't reappear on reboot.
    # Follows INTERNET_ACCESS when not set by hand: off on every answer
    # (the default below is what an unanswered box keeps).
    seed_voice_catalog: bool = True

    # ─── Custom wake words ──────────────────────────────────────
    # Where trained openWakeWord models (<slug>.onnx, optional .onnx.json
    # companion) live, served from over /v1/wake-models/ for satellites to
    # pull into their own ~/.domovoi/wake_models/ cache. A server-private
    # runtime artifact dir, like sounds_dir — kept out of the repo tree.
    wake_models_dir: str = str(Path.home() / ".domovoi" / "wake_models")
    # Where positive clips recorded on a satellite land before training, one
    # subdir per <slug>. The trainer reads <wake_clips_dir>/<slug>/ as its
    # positive set. Also server-private.
    wake_clips_dir: str = str(Path.home() / ".domovoi" / "wake_clips")
    # Wake-word TRAINER gate. Off by default: training needs a ~12 GB Docker
    # image and ~18 GB of training data, so nobody pays for it unless they
    # ask. Settings → Wake words → "Turn on wake-word training" builds the
    # image, downloads the data and then switches this and
    # wake_word_train_command on (domovoi/wake_trainer_setup.py). openWakeWord
    # training is Linux-only (piper-sample-generator), so the trainer never
    # trains in-process: it shells out to the command, which runs a Linux
    # container (scripts/wake_word/train_wake_word.py). When false the worker
    # trains nothing; a wake word queued for training sits in 'training'
    # until this is on.
    wake_word_trainer_enabled: bool = False
    # Friend Houses ("serverless messaging and friend system between
    # households", domovoi/friend_houses/): OFF by default. While off,
    # nothing runs and nothing connects: no keys, no Tor image, no daemon.
    # On, the core runs a Tor daemon in its own container whenever there's
    # a friend to reach (domovoi/friend_houses/service.py); the internet
    # answer "never" stops it.
    friend_houses_enabled: bool = False
    # Trainer outer-loop cadence (seconds). Training itself is a long shell-
    # out, so polling the queue head infrequently is fine.
    wake_word_trainer_loop_sec: float = 30.0
    # Minimum positive clips before a wake word may be promoted to training.
    # Too few and the model won't generalize; mark_training refuses below
    # this and the web Train button stays disabled.
    wake_word_min_clips: int = 15
    # Auto-stop target for a satellite recording session — how many positive clips
    # the Pi captures before it self-terminates the take. 0 => no practical auto-stop
    # (a giant 15k safety cap; the user ends the take with the Stop button). Set an
    # explicit value only if you want the session to auto-stop at a specific count —
    # e.g. a hard mic like the XVF3800 wants HUNDREDS of real clips, so don't set
    # this low; the old 2×min (~30) default was far too small.
    wake_word_record_target_clips: int = 0
    # Seconds of audio captured per recorded clip on the satellite.
    wake_word_clip_seconds: float = 2.0
    # External Linux train-command TEMPLATE. openWakeWord automatic training
    # is Linux-only (piper-sample-generator), so on Windows Domovoi this must
    # point at a WSL2 / docker-Linux / Colab pipeline that produces the
    # model. Placeholders {clips_dir} {phrase} {slug} {out} are substituted
    # before the command is split + run (subprocess, off the event loop). On
    # success the trainer expects <wake_models_dir>/<slug>.onnx to exist.
    # EMPTY (the default) disables training even when the trainer is enabled:
    # a queued row is marked failed with a runbook pointer. See
    # scripts/wake_word/README.md for the operator-supplied command. The
    # dashboard's "Turn on wake-word training" writes the repo's own wrapper
    # here. Deliberately NOT editable in Settings → Advanced: whatever
    # it names runs as the service user (domovoi/config_schema.py).
    wake_word_train_command: str = ""
    # How long one training run may take, in seconds, before the worker
    # stops it (the container with it) and marks the word failed. 0 = sized
    # to this server: 3600 when training runs on a GPU (about 20 min a word,
    # 26 the first time), on the CPU at least 7200 and more on few cores
    # (about 75 min a word on 8 cores). domovoi/wake_trainer_setup.py,
    # auto_timeout_sec.
    wake_word_train_timeout_sec: int = 0
    # The trainer's knobs, handed to scripts/wake_word/train_wake_word.py as
    # the WAKE_TRAINER_* environment of its process (the same names, so a
    # .env line or the unit's Environment= reaches the wrapper). 0 / "" =
    # the wrapper's or image's default.
    # The image the dashboard builds and every training runs.
    wake_trainer_image: str = "domovoi-wake-trainer:latest"
    # The Docker volume holding the downloaded training data (~18 GB).
    wake_trainer_cache_volume: str = "domovoi_oww_cache"
    # Synthetic positive clips (image default 5000; 20000+ cuts near-miss
    # false wakes, about 15 more minutes of GPU), validation clips (1000)
    # and training steps (50000).
    wake_trainer_n_samples: int = 0
    wake_trainer_n_samples_val: int = 0
    wake_trainer_steps: int = 0
    # The share of positives that are copies of the recorded clips (0.2).
    wake_trainer_real_target_fraction: float = 0.0
    # CPUs the training container may use (0 = all but a quarter of the
    # Docker host's, at least two left for the core, Whisper and Ollama),
    # and its memory cap in GB (it peaked at 9.3 GB of its own memory).
    wake_trainer_cpus: float = 0.0
    wake_trainer_memory_gb: int = 12

    # ─── Command recordings for tuning (opt-in per room) ───────────────
    # Nothing is recorded unless an admin turns it on for a room (V016's
    # command_capture_rooms; the Satellites drawer). Then each wake-word or
    # follow-up command from that room is kept as a 16 kHz WAV plus a JSON
    # sidecar under <command_captures_dir>/<room>/, to evaluate end-of-turn
    # detection against real speech (design notes 2026-09-28). Server-private
    # like wake_clips_dir: no web file route serves it, and the core refuses
    # to write into a directory the dashboard or a satellite can fetch from.
    command_captures_dir: str = str(Path.home() / ".domovoi" / "captures")
    # How long a recording is kept. The owner's 14 days is also the ceiling:
    # a longer value is clamped to it, a shorter one is honoured.
    command_capture_retention_days: int = 14
    # Disk cap for every room's recordings together, in MB; the oldest go
    # first once it is exceeded. One command is about 32 KB per second.
    command_capture_max_mb: int = 500

    # ─── Container guard (docs/CONTAINER_GUARD.md) ─────────────────────
    # The core checks the Docker containers it expects — the compose stack,
    # each room's music player, every plugin's declared containers — every
    # interval. A failure alerts on the dashboard banner and paired phones;
    # signs of tampering also freeze plugin installs/upgrades/enables,
    # satellite code and payload pushes, satellite media prep and updates
    # until an admin clears the incident. Off: nothing is checked and
    # nothing freezes (open incidents stay until cleared or resolved).
    container_guard_enabled: bool = True
    container_guard_interval_sec: float = 30.0
    # Nothing is judged this long after the core starts (the update unit and
    # a reboot start everything at once).
    container_guard_boot_grace_sec: float = 180.0
    # A failure must last this long (and two checks) before it alerts, so a
    # restart never pages anyone; Docker itself not answering, longer.
    container_guard_failure_grace_sec: float = 120.0
    container_guard_daemon_grace_sec: float = 300.0
    # A tamper finding must be seen on two checks at least this far apart.
    container_guard_tamper_confirm_sec: float = 25.0
    # Whether this install runs domovoi/docker-compose.yml (postgres,
    # flyway, searxng, letta): "auto" = yes when DATABASE_URL is the compose
    # Postgres's published address (loopback port 6432); "on" / "off" say so.
    container_guard_compose: str = "auto"

    # ─── Satellite logs retained on the server ─────────────────────────
    # A satellite's log ring is RAM and dies with its process; from
    # 2026-10-09 a satellite pushes its lines (`log_push`: the spool it
    # kept while disconnected, then the last 30 s of its ring every 30 s)
    # and the core appends them to <satellite_logs_dir>/<room>.log, 1 MB
    # per room plus one rotation (domovoi/satellite_health.py). The lines
    # include every transcript the room heard, so the directory is
    # server-private like wake_clips_dir and read only through the
    # admin-read logs route.
    satellite_logs_dir: str = str(Path.home() / ".domovoi" / "satellite-logs")
    # How often the core's pruner deletes expired recordings, enforces the
    # cap and removes anything left for a room that is no longer opted in.
    command_capture_pruner_interval_sec: float = 3600.0
    # How often the core deletes guests (V023 guests_seen: a guest's
    # self-asserted id, address and user agent) not seen for 30 days.
    guests_seen_pruner_interval_sec: float = 3600.0
    # How often the core deletes support-session transcripts past 30 days
    # and over 200 MB in all (domovoi/support_sessions.py).
    support_session_pruner_interval_sec: float = 3600.0
    # How often the media catalogue (domovoi/media_understanding/catalog.py)
    # looks whether a walk is due: a full stat()-only walk of Pictures and
    # Videos once an hour, sooner after "Rescan" or an upload.
    media_catalog_interval_sec: float = 60.0
    # Where the two face models (YuNet, SFace; domovoi/media_understanding/
    # face_models.py) are fetched, pinned by SHA-256, when an admin turns
    # faces on. Never shipped; server-private, never served.
    face_models_dir: str = str(Path.home() / ".domovoi" / "face_models")
    # Where the GeoNames town list (domovoi/media_understanding/geocode.py)
    # is fetched, pinned by SHA-256, when an admin turns photo locations on.
    # Read on this server only: no coordinate is ever sent anywhere.
    place_names_dir: str = str(Path.home() / ".domovoi" / "place_names")

    # ─── MPD (lazy per-room provisioning) ──────────────────────────────
    # An MPD daemon per voice-satellite room keeps playback queues / current
    # track / volume independent across rooms. Containers are spawned on
    # first WebSocket connect for an unknown room_id (see
    # `mpd_provisioner.py`) and persisted in the `mpd_rooms` table so port
    # assignments survive server restart. No teardown on disconnect —
    # idle MPDs cost ~20 MB RAM each and Pis routinely drop WiFi.
    #
    # mpd_host is where MPD's control port lives from the core's POV.
    # Always loopback — the containers run on the same host — and always
    # the IPv4 LITERAL, never the name "localhost": the control port is
    # published on 127.0.0.1 alone, so a dual-stack name would try ::1
    # first and reach nothing. See MPD_CONTROL_BIND above and the
    # validator below, which pins a loopback name to it.
    # mpd_http_base is the URL prefix the Pi uses to reach the per-room
    # HTTP stream — needs a LAN-routable hostname (not localhost, which
    # resolves to the Pi itself). "auto" (the default; blank means the
    # same) builds it from this host's LAN IPv4 each time a stream URL is
    # handed out, so it follows a DHCP address change — see
    # domovoi/lan_address.py, which falls back to "http://localhost" when
    # no LAN address can be found. Any other value is used as written:
    # set one on a multi-NIC host, or to hand out a hostname instead.
    mpd_host: str = MPD_CONTROL_BIND
    mpd_http_base: str = "auto"

    @field_validator("mpd_host")
    @classmethod
    def _pin_mpd_host_to_the_control_bind(cls, value: str) -> str:
        """Keep the address we dial in step with the address we publish.

        Every install created before the control port moved to loopback
        has `MPD_HOST=localhost` in its .env — so did `.env.example` —
        and that name resolves to ::1 first, where nothing is listening.
        Rewriting it here repairs those installs on the next restart
        without an operator edit and without re-exposing the control port
        to the LAN. A host that is NOT a loopback alias is left exactly as
        written: that is an operator pointing at an MPD of their own, and
        the address is theirs to choose.
        """
        host = (value or "").strip()
        return MPD_CONTROL_BIND if host.lower() in _DUAL_STACK_LOOPBACK_NAMES else host

    # Image tag the provisioner builds + runs. Kept stable so existing
    # containers can be `docker start`-ed without recreating them.
    mpd_image_tag: str = "domovoi-mpd:latest"

    # Container + volume name prefixes. The provisioner appends a docker-
    # safe form of the room_id. Example: room "kitchen" → container
    # `domovoi-mpd-kitchen`, volume `domovoi-mpd-kitchen-data`.
    mpd_container_prefix: str = "domovoi-mpd-"
    mpd_volume_prefix: str = "domovoi-mpd-"

    # First room gets these ports; subsequent rooms get the next free pair
    # (max + 1). Bases sit at 6650/8050 — clear of MPD's conventional 6600
    # range and the 8001+ range — so Domovoi's per-room daemons can coexist
    # with any other MPD fleet already running on the same machine.
    mpd_port_base_control: int = 6650
    mpd_port_base_http: int = 8050

    # How long to wait for a freshly-spawned MPD's control port after
    # `docker run`. First boot does library scan + httpd init; tens of
    # seconds is normal on a big library. We log a warning instead of
    # raising on timeout so non-music handlers keep working.
    mpd_provision_timeout_sec: float = 30.0

    # Volume every freshly (re)started MPD daemon is pinned to. The
    # satellite's hardware mixer is the single volume control for both TTS
    # and music, so MusicHandler keeps MPD at 100% to avoid double
    # attenuation (hardware × MPD). MPD persists volume in its state file,
    # so a room whose data volume was wiped — or one created before the
    # provisioner learned to pin — can boot at a stale/low level and
    # silently attenuate music. The provisioner re-asserts this on every
    # container start so that invariant holds without waiting for the user
    # to issue a volume command. Keep at 100 unless you deliberately want
    # MPD, not the satellite, to be the attenuator.
    mpd_startup_volume: int = 100

    # Fallback timeout for the music_ready handshake. Handlers queue the
    # song into MPD paused; the streaming layer asks the Pi to spawn
    # mpg123 (music_start frame) and waits for a `music_ready` frame back
    # before resuming MPD. If the Pi never replies — old satellite that
    # doesn't speak the new frame, dead WS, etc. — we resume after this
    # many seconds so playback isn't held hostage. Must comfortably exceed
    # the satellite's `music_prime_sec` plus worst-case TTS drain.
    music_prepare_fallback_sec: float = 5.0

    # How long a music_start may wait for the room's MPD stream to serve.
    # The satellite's mpg123 connects the moment the frame arrives, and a
    # daemon that has not played since it started has no stream open yet
    # (see clients/mpd.ensure_stream_serving): the core opens it and probes
    # until it answers, up to this long, before sending the frame. One
    # local request when the stream is already up; a slow stream URL can
    # need a second or two. The frame goes out either way.
    music_stream_ready_timeout_sec: float = 3.0

    # ─── Music library path (provider downloads land here; MPD reads same dir) ──
    # Host path. MPD container mounts this read-only as /music.
    music_dir: str = os.path.expanduser("~/Music")

    # ─── Library cover art ──────────────────────────────────────────────
    # No setting: GET /api/music/library/{id}/cover reads the picture from
    # the file, or its album folder, on request and stores nothing (owner
    # decision 2026-10-02). A COVER_ART_DIR left in an .env is ignored, and
    # an old ~/.domovoi/cover_art directory is safe to delete.

    # ─── Videos library + Videos tab ────────────────────────────────────
    # Host path exposed as the core:videos Files library and walked by the
    # Videos tab (which walks every other Files library too). Created at
    # boot like the other core library dirs.
    videos_dir: str = os.path.expanduser("~/Videos")

    # ─── Video poster cache (browser/Android Videos tab) ────────────────
    # The web backend caches one ffmpeg-extracted poster frame per video
    # here, keyed by a hash of (library, path, mtime, size) with a
    # ``.none`` sentinel for files ffmpeg can't read,
    # so unplayable/artless files aren't re-probed on every request. The
    # GET /api/videos/poster endpoint owns this dir; nothing else touches it.
    video_posters_dir: str = os.path.expanduser("~/.domovoi/video_posters")

    # ─── Pictures library + Images tab ──────────────────────────────────
    # Host path exposed as the core:pictures Files library and walked by the
    # Images tab. Generated images land in the "Domovoi Generated" subfolder.
    pictures_dir: str = os.path.expanduser("~/Pictures")
    # Browser-thumbnail cache for the Images tab (Pillow-resized, keyed by
    # size bucket + content hash with .none sentinels — cover-art pattern).
    image_thumbs_dir: str = os.path.expanduser("~/.domovoi/image_thumbs")

    # (Image GENERATION is not a core feature — it ships as the separately
    # installed Image Generation plugin, which manages its own ComfyUI
    # engine and config under the IMAGEGEN_ prefix.)

    # ─── Spoken audio (Podcasts + Audiobooks) ─────────────────────────
    # Host paths, mirroring music_dir. Downloaded podcast episodes land in
    # podcasts_dir; local audiobook files (.m4b / per-chapter folders) live
    # in audiobooks_dir. Both are bind-mounted READ-ONLY into every per-room
    # MPD container as nested subdirs of /music (see mpd_provisioner.py) so
    # MPD indexes and can stream them to satellites, exactly like music_dir.
    podcasts_dir: str = os.path.expanduser("~/.domovoi/podcasts")
    audiobooks_dir: str = os.path.expanduser("~/.domovoi/audiobooks")

    # Podcast feed poller ("automatic podcast downloads"). OFF while the
    # internet question is unanswered; otherwise its default follows the
    # answer (PROFILE_DEFAULTS: on for always, off for sometimes and never),
    # and a hand-set value wins. It needs the internet, so it skips its
    # rounds while offline. When enabled, the poller walks podcast_subscriptions, records
    # new episodes, enqueues the newest-N for download, and LRU-evicts older
    # downloaded episodes past each sub's keep_n.
    podcast_feed_poller_enabled: bool = False
    # Outer-loop cadence — how often the poller checks every subscription's
    # feed. Feeds update on the order of hours/days, so 30 min is generous;
    # per-feed last_polled_at isn't separately throttled (the whole set is
    # cheap: one HTTP GET + parse each).
    podcast_feed_poller_interval_sec: float = 1800.0
    # Calendars by link (V055, domovoi/calendar_feeds.py): how often the
    # refresher looks for a calendar that is due. Each calendar is read
    # every 30 min (every 2 h when the internet answer is "sometimes"),
    # backing off after failures; never under "never".
    calendar_feed_tick_sec: float = 300.0
    # Update notices (domovoi/update_notice.py, 1.5.0): look for a new
    # signed Domovoi release once a day and at start, only when this is on
    # AND the internet answer is Yes (always). Nothing is ever installed by
    # itself. The About & updates card owns the checkbox.
    update_auto_check: bool = True
    # How often the update-notice worker wakes to see whether a check is
    # due (the check itself runs once a day). Read at start.
    update_check_tick_sec: float = 3600.0
    # Default newest-N episodes to keep downloaded per show. Per-subscription
    # keep_n overrides this; used only as the default when a subscription
    # doesn't set its own. LRU eviction removes downloaded episodes beyond
    # this window (the file is deleted, the row flips to 'skipped').
    podcast_keep_n: int = 5
    # Podcast artwork the SERVER fetched (on subscribe and on each feed
    # poll) and serves at /api/podcasts/subscriptions/{id}/artwork, so the
    # browser and the phone never load a publisher's image themselves.
    podcast_artwork_dir: str = os.path.expanduser("~/.domovoi/podcast_artwork")
    # Audiobook indexer cadence (like library_fingerprinter_inner_loop_sec).
    # Books are added rarely (drop an .m4b in, import a LibriVox title), so a
    # slow poll is fine; the startup sweep + a manual reindex endpoint cover
    # the interactive cases.
    audiobook_indexer_enabled: bool = True
    audiobook_indexer_interval_sec: float = 300.0
    # How often a room that is PLAYING an audiobook has its place in the
    # book saved (domovoi/workers/room_book_positions.py). Before
    # 2026-10-20 a room's place was saved only when a voice command moved
    # it, so "resume my book" there, and the app's "Continue from the
    # kitchen", went back to where it last started.
    room_book_positions_interval_sec: float = 30.0

    # ─── Documents suite (Documents / Spreadsheets / Drawings) ─────────
    # Root of user document storage. Mirrors music_dir: a single FLAT dir
    # holding every type mixed together (a .md, .xlsx, and .excalidraw
    # all sit side-by-side). The pages are filtered VIEWS over this one
    # directory, never separate stores. The web backend reads this via
    # `from domovoi.config import settings as core_settings` exactly like
    # music.py reads music_dir. Editing is fully homegrown/in-page
    # (markdown doc editor, Univer sheet grid, Excalidraw) — the former
    # OnlyOffice/Collabora sidecar containers are retired.
    documents_dir: str = os.path.expanduser("~/Documents")
    # Font families an admin added for the whole house through "More fonts"
    # (web/backend/api/fonts.py): one folder per family, the font files as
    # fetched from the google/fonts repository plus their licence file, and
    # the cached catalogue. The bundled set lives in web/static/fonts.
    fonts_dir: str = os.path.expanduser("~/.domovoi/fonts")
    # MilkDrop presets an admin added for the whole house on the Now Playing
    # screen's visualizer (web/backend/api/visualizer.py): one JSON file per
    # preset, already converted to Butterchurn's format. The standard set
    # ships in web/static/visualizer/presets.
    visualizer_presets_dir: str = os.path.expanduser("~/.domovoi/visualizer_presets")

    # ─── Media acquisition queue (design §4.8) ─────────────────────────
    # The queue holds USER-requested media (voice adds, dashboard adds,
    # save-to-device) until an installed provider plugin fulfills them —
    # core never initiates acquisitions on its own.
    # Terminal-failure ceiling: a fulfiller retrying via `fail(retry_in=…)`
    # flips the row to 'failed' once attempts reaches this. Fulfiller poll
    # cadence is each provider plugin's own setting, not core's.
    acquisition_max_attempts: int = 3
    # Every acquisition's budget, whatever the fulfilling plugin's own
    # limits are: a claimed row still running after acquisition_max_seconds
    # is failed for good (swept every acquisition_budget_sweep_interval_sec),
    # and a completion past that time, or whose file is bigger than
    # acquisition_max_bytes, is refused and its file removed. 0 turns that
    # limit off.
    acquisition_max_seconds: float = 3600.0
    acquisition_max_bytes: int = 1024 * 1024 * 1024
    acquisition_budget_sweep_interval_sec: float = 60.0
    # Add-by-URL without an admin session: at most this many link adds may
    # wait in the queue at once (an admin's adds count; only the callers
    # without an admin session are turned away).
    acquisition_open_url_pending_cap: int = 10
    # Cadence of the core playback-state sweeper (stale now-playing stamps,
    # natural-end music_stop pushes to the Pi).
    playback_sweeper_interval_sec: float = 5.0

    # ─── Two-way drop-in (live room-to-room audio) ─────────────────────
    dropin_enabled: bool = True
    # How a target room accepts an incoming drop-in:
    #   'auto'    → the target's mic opens immediately (Alexa-style)
    #   'confirm' → a SPOKEN "drop in on X" prompts the target first; a
    #               dashboard click or a phone call still opens at once
    #   'ring'    → every caller rings: spoken, dashboard/HTTP and phone.
    #               Nothing is bridged until someone in the target room
    #               says yes to their own satellite.
    dropin_accept_mode: str = "auto"

    @field_validator("dropin_accept_mode", mode="before")
    @classmethod
    def _dropin_accept_mode_any_case(cls, value: object) -> object:
        # "Ring" reads as "ring": the handlers compare the plain spelling.
        return value.strip().lower() if isinstance(value, str) else value

    # How long a call waits for the asked room to answer (confirm and ring
    # modes). A phone gives up after this; the room's ask carries an
    # expires_at of this plus a short prompt allowance, and a "yeah" after
    # it connects nothing (F-2: a late yes used to pair two rooms that were
    # both still connected).
    dropin_ring_timeout_sec: float = 30.0
    # Auto-end a call after this many seconds of two-way silence.
    dropin_silence_timeout_sec: float = 20.0
    # Echo mitigation for calls between NEARBY rooms. The XVF3800's on-chip
    # AEC cancels each Pi's own speaker, but not a neighbor's speaker bleeding
    # in through a doorway — so close rooms can echo/ring. Relay frames quieter
    # than this (dBFS) aren't forwarded to the peer — silences bounced echo /
    # room tone — and (since only gate-passing frames reset the silence timer)
    # this lets dropin_silence_timeout_sec actually fire on a genuinely quiet
    # call. Lower = more permissive; -120 ~ disabled. To lower call loudness on
    # the fly, just use the normal voice volume command mid-call ("hey jarvis,
    # turn it down to 3") — same wake-during-call path as "hang up". 'hot'-
    # editable via the web gear.
    dropin_relay_gate_dbfs: float = -55.0

    # Speaker tuning (domovoi/room_calibration.py): measure a satellite's
    # real output delay on its own when it joins or moves into a room with
    # other speakers, once (debounced), only while the room is idle (nothing
    # playing, no turn) and never in its quiet hours (it waits for them to
    # end). On by default (owner decision 2026-11-22): the run plays a short
    # chirp from every speaker in the room. Off: only the room drawer's
    # "Tune the speakers" runs it.
    room_calibration_auto: bool = True

    # ─── Media-play history ─────────────────────────
    # The Satellites "Recently played" tab records one row per play.
    # The pruner deletes rows older than this many days so the table
    # doesn't grow unbounded; <= 0 disables pruning (keep forever).
    media_plays_retention_days: int = 90
    media_plays_pruner_interval_sec: float = 21600.0  # 6h

    # ─── Voice history (owner, 2026-10-17; domovoi/voice_history.py) ────
    # How long what people say to Domovoi, and what it answered, is kept:
    # "30", "90" (the default), "365" days, or "forever". Once a day the
    # core deletes everything older from intents_log and conversation_log,
    # the rooms' short-term conversations (sessions idle that long; older
    # exchanges in a room still talking) and the satellites' logs kept on
    # this server. "Keep voice history" is edited in Settings → Privacy
    # (People → Voice history and System → Advanced → Privacy link there); a
    # save prunes at once. (Settings → Privacy → Command recordings is the
    # opt-in recordings, not this.)
    # Never fatal and never shorter than asked: see the validator.
    voice_history_keep: str = VOICE_HISTORY_KEEP_DEFAULT
    # How often the pruner looks (workers/voice_history_pruner.py): it
    # finishes an open "Delete all voice history" (one a restart cut short)
    # and runs the retention when the last run is a day old.
    voice_history_pruner_interval_sec: float = 3600.0
    # How often Memory use's tick looks (workers/smart_memory.py): it counts
    # the talking hours again hourly and loads the models as a block of
    # them begins.
    smart_memory_interval_sec: float = 60.0

    @field_validator("voice_history_keep", mode="before")
    @classmethod
    def _voice_history_keep_known(cls, value: object) -> str:
        return normalize_voice_history_keep(value)

    # ─── Listening history (Up next P1, 2026-11-12; domovoi/music_listens.py) ─
    # How long the songs each player played, and for whom, are kept
    # (music_listens, V051): "365" days (the default), "90", or "off" =
    # don't keep any (nothing new is recorded, what is kept is deleted).
    # Settings → Privacy → Listening history; a save prunes at once.
    music_listens_keep: str = MUSIC_LISTENS_KEEP_DEFAULT
    # How often the pruner deletes what is older (workers/music_listens_pruner.py).
    music_listens_pruner_interval_sec: float = 21600.0  # 6h

    @field_validator("music_listens_keep", mode="before")
    @classmethod
    def _music_listens_keep_known(cls, value: object) -> str:
        return normalize_music_listens_keep(value)

    # ─── Library enricher ──────────────────────────────────────────────
    # Walks library_tracks for files with no enriched_at and tries to
    # identify each one via AcoustID (Chromaprint fingerprint → MusicBrainz)
    # and shazamio (Shazam's API). Updates title/artist/album/MB-ID
    # with the canonical values. See domovoi/workers/library_enricher.py.
    # Follows INTERNET_ACCESS when not set by hand: on for always and
    # sometimes only with an AcoustID key or shazamio installed (without
    # either there is nothing to ask), off for never; an unanswered box
    # keeps the default below.
    library_enricher_enabled: bool = True
    # An AcoustID APPLICATION key — register one (free) at
    # https://acoustid.org/new-application. pyacoustid's lookup needs the
    # application key; the personal "user API key" on your AcoustID
    # profile page is for submitting fingerprints and is rejected here.
    # Empty string = AcoustID is skipped, shazamio carries the load alone.
    acoustid_api_key: str = ""
    # Polite delay between API calls. AcoustID's free tier is "be
    # reasonable" — 1/sec keeps us well under any threshold.
    library_enricher_delay_sec: float = 1.0
    # Minimum AcoustID match score (0–1). Below this, ignore the
    # match and fall through to Shazam — protects against AcoustID's
    # occasional confident-but-wrong responses on noisy fingerprints.
    library_enricher_acoustid_min_score: float = 0.7
    # Genre and year for the tracks already in the library (V050): the
    # indexer never updates a row it has, so a paced backfill re-reads the
    # tags of every row not yet read (domovoi/workers/library_tag_backfill.py),
    # a batch per tick. Local only: nothing leaves the house.
    library_tag_backfill_interval_sec: float = 1.0
    # The year of a track whose tags give none but which has a MusicBrainz
    # recording id: asked of MusicBrainz (first-release-date), the recording
    # id only, a small batch per tick at one request a second — only while
    # library_enricher_enabled is on, internet access is not "never" and the
    # server is online (domovoi/workers/library_year_fetch.py).
    library_year_fetch_interval_sec: float = 30.0

    # ─── Spoken-name matching (music) ───────────────────────────────────
    # "play suicide boys" finds $uicideboy$, "play generation" GENER8ION:
    # a spoken request is matched against the library by how names SOUND
    # (domovoi/handlers/shared/spoken_names.py, library_match.py) before
    # MusicHandler's plain MPD text search runs. Off = the text search only,
    # exactly as before. All five apply immediately (read per request/tick).
    music_match_enabled: bool = True
    # Score (0-1) at or above which the best match plays without asking.
    # 0.90 / 0.75 were fixed BEFORE the 2026-10-02 held-out gate was run and
    # are measured, not tuned, by it — never move them to make the gate pass.
    music_match_play_threshold: float = 0.90
    # Score at or above which (and below the play score) Domovoi asks "did
    # you mean X?" instead of playing; below it, today's search runs. An ask
    # score at or above the play score means "never ask".
    music_match_ask_threshold: float = 0.75
    # Ask "did you mean X?" in that middle band (owner decision 2026-10-02).
    # Off = the middle band falls through to today's search.
    music_choice_enabled: bool = True
    # Find a song by words from its lyrics: "play the song that goes …",
    # "what's the song that goes …", and — when "play <name>" finds nothing by
    # that name — the words as a lyric (handlers/shared/lyric_search.py). Uses
    # the lyrics Domovoi has (V021). Applies immediately.
    lyrics_search_enabled: bool = True
    # The lyric-search line index's cadence (workers/lyrics_index.py).
    lyrics_index_interval_sec: float = 10.0
    # Fetch spoken aliases ("Dead Mouse" for deadmau5) for the library's
    # artists from MusicBrainz — OPT-IN, OFF by default: it sends artist names
    # from the library to musicbrainz.org — including names taken from
    # "Artist - Title" file names of untagged files — at 1 request/s (about
    # an hour and a half the first time for a library of ~2,000 artists, then
    # one request per new artist), and only while the server is online.
    # Legal names, and a person's names that share a word with one, are
    # filtered out. See domovoi/workers/library_alias_fetch.py.
    music_alias_fetch_enabled: bool = False
    # The fetch worker's cadence (it looks up a small batch per tick).
    music_alias_fetch_interval_sec: float = 30.0
    # ─── Lyrics (V021; domovoi/lyrics/, workers/lyrics_scan.py, lyrics_fetch.py) ──
    # Lyrics come from a .lrc next to the song (same name, any case), then from
    # the song's own tags — read from the files every few minutes; nothing
    # leaves the house for them. LRCLIB (lrclib.net) adds timed lyrics for
    # songs that have none of their own: OPT-IN, off while the internet
    # question is unanswered; otherwise its default follows the answer
    # (PROFILE_DEFAULTS: on for always and sometimes, off for never), and a
    # hand-set value wins. It sends a song's title, artist, album and length,
    # about one request a second, only while the server is online.
    lyrics_lrclib_enabled: bool = False
    # Save LRCLIB's timed lyrics as a .lrc next to the song when it has none
    # (never touches a .lrc somebody else made). Only while LRCLIB is on.
    lyrics_write_lrc: bool = True
    # The local scan's cadence (it re-reads only files that changed).
    lyrics_scan_interval_sec: float = 300.0
    # The LRCLIB worker's cadence (a small batch per tick, ~1 request/s).
    lyrics_fetch_interval_sec: float = 5.0
    # ─── ListenBrainz for Up next (V056; workers/listenbrainz_fetch.py) ──
    # Two switches, each off while the internet question is unanswered;
    # otherwise their defaults follow the answer (PROFILE_DEFAULTS) and a
    # hand-set value wins. Both send only MusicBrainz ids (public catalogue
    # ids) of the library's artists or songs to listenbrainz.org, about a
    # request a second, only while the server is online, from the
    # background worker alone: building a queue never asks the network.
    # Switching one off stops its requests and deletes what it stored, so
    # the mix is the library's own again.
    #   similar artists: one request per library artist with an id, asked
    #     again after 90 days ("similar to <artist>" picks).
    #   popularity: listen counts for songs with a recording id, 100 songs
    #     a request, asked again after 30 days (an artist's well-known
    #     songs come up a little more often).
    music_similar_artists_enabled: bool = False
    music_popularity_enabled: bool = False
    listenbrainz_fetch_interval_sec: float = 60.0

    # â”€â”€â”€ Cover art from the Cover Art Archive (V058; workers/library_cover_art.py) â”€â”€
    # For a track whose identity is confirmed (song recognition's match, a
    # "Needs review" choice, or the file's own MusicBrainz id), fetch its
    # album's front cover from coverartarchive.org and write it into the
    # file (MP3 and FLAC; other formats keep it in Domovoi's own copy).
    # OPT-IN, off while the internet question is unanswered; otherwise its
    # default follows the answer (on for always and sometimes, off for
    # never), and a hand-set value wins. Sends the album's MusicBrainz id.
    library_cover_art_enabled: bool = False
    # "replace": the archive's cover replaces the art a file has (the
    # file's own pictures are kept for Undo); "add_missing": only files with
    # no art of their own (embedded or a cover image in the folder) get one.
    library_cover_art_mode: str = "replace"
    # The worker's cadence (a small batch per tick, ~1 request/s).
    library_cover_art_interval_sec: float = 20.0
    # Where the original pictures (for Undo) and the covers of files Domovoi
    # doesn't write are kept. Never inside the music folder.
    cover_art_dir: str = os.path.expanduser("~/.domovoi/cover_art")

    # ─── Session context ───────────────────────────────────────────────
    session_recent_turns_cap: int = 20

    # ─── Voice profiling (VoiceProfileHandler) ────────────────────────
    voice_profile_soft_tier_sec: int = 3600       # below → LOW urgency
    voice_profile_hard_tier_sec: int = 14400      # above → HIGH urgency

    # Every cosine setting below is on the scale of voice ID's speaker
    # model (3D-Speaker's ERes2Net since 1.3.0; Resemblyzer's scores sat
    # around 0.6-0.85, this model's around 0.1-0.75, so the old values
    # don't carry over). Each was chosen with scripts/eval_voice_id.py
    # --tune (48 synthetic speakers, 16 two-person households enrolled with
    # one introduction, 16 guests, 7 simulated rooms: near, far, music, a
    # TV; 2026-11-14), by the house rule that a wrong name is worse than
    # none: no room may name the wrong person more than 1 % of the time.
    #
    # Cosine-similarity threshold for "this embedding matches a known
    # person": the lowest at which no room named the wrong person more
    # than 1 % of the time (0.58; the TV room, another voice talking under
    # the command, is the one that sets it). There it names the speaker in
    # 66 % of office commands, 51 % kitchen, 34 % dining, 19 % garage.
    # Lower lets similar voices collide, higher rejects the same person on a
    # distant mic. Tunable per household.
    voice_profile_match_threshold: float = 0.58

    # Added to the threshold for a person scored against samples from the
    # turn's own room (domovoi/voice_identifier.py, ``room_person_scores``).
    # A room's mic and echo are in every sample it keeps, so anyone heard
    # there scores a little closer to them. With Resemblyzer that named the
    # wrong person up to 9 % of the time (hence 0.03 then). With ERes2Net
    # the quiet rooms named nobody wrongly at any margin from 0 to 0.08
    # (eval --tune, step 3), and only the TV room moved: 1.00 % wrong at
    # +0, exactly on the ceiling, 0.87 % at +0.01. So 0.01, the least that
    # keeps a little room under the ceiling (each 0.01 costs about 1.5
    # points of commands named).
    voice_profile_same_room_margin: float = 0.01

    # A turn whose speech stands less than this far (dB) above the rest of
    # the recording — music, a TV, a running machine under the command — is
    # scored but nobody is named from it, and no room learns from it
    # (outcome ``noisy``). The voice under music is coloured by it: in the
    # simulated garage the right person and the wrong one score alike.
    # Kept at 10 for ERes2Net (eval --tune, step 4): below it the simulated
    # music rooms named nobody wrongly at any gate, and a gate of 8 or less
    # let 3 % of commands under moderate music be named, but that music
    # has no singing, and a voice under the command (the TV room, scored at
    # ~22 dB, which no gate reaches) is the hardest case there is, so the
    # gain isn't worth trusting songs with vocals to the threshold.
    voice_profile_noisy_snr_db: float = 10.0

    # How far ahead of the next-closest person the best one must score
    # when both clear the threshold. Inside this gap the voice is
    # "ambiguous" and nobody is named — two similar voices (same-sex
    # adults on a far-field mic, single short enrollment clips) otherwise
    # get a coin flip that can land on the wrong person every time.
    # Kept at 0.05: on the eval corpus any margin from 0 to 0.10 gave the
    # same results at 0.58 (eval --tune, step 2: two members both clearing
    # the threshold never happened there), so the guard stays as it was.
    voice_profile_match_margin: float = 0.05

    # Minimum utterance length (in seconds of int16 PCM @ 16 kHz) before
    # we even attempt embedding — and of the speech left once the silence
    # around it is trimmed (domovoi/voice_prep.py). A speaker embedding needs
    # about a second of voice to be stable (kept at 1.0 for the ERes2Net
    # model in 1.3.0: the eval corpus's commands are 1.5-3 s, so it can't
    # say a shorter floor is safe); sub-second clips are mostly noise and
    # produce embeddings that match nobody, polluting the audit trail.
    voice_profile_min_utterance_sec: float = 1.0

    # A satellite's introduction collects a few clips of the new voice
    # (handlers/voice_profile.py: the spelling, counting to ten, one
    # sentence). A reply clip joins the voiceprint only when its cosine to
    # the mean of the clips collected so far is at least this, so somebody
    # else in the room answering ("one, two, three …") isn't mixed into the
    # person's voice; a clip below it counts as if it were too short.
    # Below the match threshold on purpose: one person's short clips score
    # lower against each other than against a voiceprint built from several.
    voice_profile_intro_clip_min_similarity: float = 0.45

    # ONNX Runtime threads for one voice embedding (the speaker model,
    # domovoi/clients/speaker_encoder.py), on the speech executor beside
    # Whisper.
    voice_profile_encoder_threads: int = 2

    # ─── Learning a voice room by room ─────────────────────────────
    # Each satellite's mic and room colour a voice differently, and a
    # person enrolls in just one room. A *confident* match — at least
    # `near_threshold_margin` above the threshold, with nobody else even
    # reaching it — counts towards learning that person's voice in the
    # room it came from; after `reenroll_after` of them in a row there,
    # the clip is saved as their sample for that room (one per room).
    #
    # Matches inside the near band [threshold, threshold + margin] are
    # NEVER saved. They used to be (as "drift re-enrollment"), which is
    # exactly the band where the wrong person wins: one borderline
    # mix-up saved one voice into another person's profile and made the
    # mix-up permanent. The setting names are kept so existing .env
    # overrides still apply.
    #
    # For ERes2Net (eval --tune, step 5): from +0.04 up, no confident match
    # in any room but the TV one named the wrong person (2 in the office at
    # +0, none at +0.04); 0.05 keeps that with a little headroom, while
    # still counting about 45 % of office and 15 % of dining commands
    # towards learning. In the TV room, a voice under the command, some
    # confident wrong names remain at any band short of +0.20; three in a
    # row of one person in one room is what it takes to learn there.
    voice_profile_drift_near_threshold_margin: float = 0.05
    voice_profile_drift_reenroll_after: int = 3

    # ─── Phone-mic voice samples (V026) ─────────────────────────────
    # A person's samples from the app's chat mic are kept apart from
    # their satellite samples (``voice_profiles.source = 'phone'``):
    # satellites never match them, and a phone turn matches them first.
    # They are only ever added on purpose ("my name is …" said into the
    # chat mic, then "yes"), never learned passively. At most this many
    # per person; adding one more drops their oldest phone sample.
    voice_profile_phone_sample_cap: int = 3

    # ─── Third-party intro flow ────────────────────────────────────────
    # When a known speaker says "Domovoi, this is Alex," we park an
    # expectation in sessions.context for the rest of the window and
    # buffer any unknown-voice utterances into clusters. When the
    # introducer next speaks AND a cluster scores above the classifier
    # threshold, we append "By the way, was that <name>?" to their
    # response and enroll on a yes.
    third_party_intro_ttl_sec: int = 600  # 10 minutes
    # Cosine similarity above which two unknown-voice samples merge
    # into the same cluster. Looser than the match threshold because
    # we'd rather pool same-speaker samples than split them. For ERes2Net
    # (eval --tune, step 6, one utterance against another in the quiet
    # rooms): at 0.50 two commands of one voice merge 65 % of the time and
    # two different voices 0.26 % (0.45: 78 % / 0.88 %; 0.70, near
    # Resemblyzer's old value: 7 % / 0 %, which would split nearly everyone).
    third_party_cluster_merge_threshold: float = 0.5
    # Minimum classifier confidence to surface a "was that Alex?" ask.
    # Below this, the cluster stays buffered for the next introducer
    # turn; the TTL eventually drops it if nothing materializes.
    third_party_classifier_threshold: float = 0.6
    # Minimum total audio across a cluster before we even bother running
    # the classifier: about one and a half commands' worth of voice.
    third_party_min_cluster_audio_sec: float = 1.2

    # ─── Implicit memory extraction ────────────────────────
    # Background worker that walks ``conversation_log`` for known
    # people and surfaces long-term-worthwhile facts as
    # ``memories`` rows with ``source='implicit', status='pending'``.
    # Confirmed pending rows promote to ``active`` via the router-side
    # surfacing flow ("hey, you've mentioned X — should I remember
    # that?"). Off-by-default switch lets a household opt out
    # entirely without removing the worker.
    memory_extractor_enabled: bool = True
    # Outer-loop cadence. The threshold check is cheap so polling
    # frequently is fine, but extraction itself ties up the QA model
    # for a few seconds — 60s keeps the worker from contending with
    # interactive turns when the household is chatty.
    memory_extractor_loop_sec: float = 60.0
    # New ``conversation_log`` rows since last extract needed before
    # we re-run. 20 is roughly one substantial conversation; tune up
    # if extracts feel too frequent, down if the household talks
    # constantly and we miss patterns.
    memory_extractor_threshold_turns: int = 20
    # Minimum LLM confidence to write a pending memory. The extractor
    # asks Ollama for a {fact, confidence} JSON list; rows below this
    # threshold are dropped on the floor (logged at DEBUG). Anything
    # we DO write is awaiting user confirmation, so this is a quality
    # filter, not a safety boundary.
    memory_extractor_min_confidence: float = 0.6
    # At most one memory offer ("Should I remember X?") per person per
    # this many seconds, whichever pending fact it is; also the wait
    # before an unanswered offer gets one fresh shot, its last. 24h: several
    # pending facts don't take turns riding on every answer.
    memory_extractor_offer_cooldown_sec: int = 86400
    # Per-extraction transcript budget. Pull at most N turns of
    # conversation_log for each pass — keeps the Ollama prompt under
    # a few KB even when the threshold is bumped high.
    memory_extractor_max_turns_per_pass: int = 80

    # ─── News ───────────────────────────────────────────────────
    # Per-person topics of interest + house-scope geographic briefings,
    # fed by RSS with SearxNG-assisted feed discovery, summarized per-person
    # by the local Ollama. Gating mirrors the radio worker pattern.
    #
    # `news_enabled` is the master switch: it gates the daily background
    # fetch of the general (local/national/global) briefing AND the news
    # worker's registration. Off = no background fetch, and the verbal
    # briefing has only whatever's already cached.
    news_enabled: bool = True
    # Hour of day (0-23, local time) the daily fetch runs. Early morning so
    # the briefing is ready before anyone asks "what's the news today".
    news_fetch_hour: int = 5
    # Rolling retention window. Items older than this are swept after each
    # fetch — EXCEPT favorited items, which are never auto-deleted.
    news_retention_days: int = 90
    # Gates ONLY the daily background job's fetching of topics-of-interest
    # feeds. It does NOT authorize any verbal fetch — those confirm per
    # request (see NewsHandler). Off by default: a household opts in to
    # having Domovoi pull their topic feeds every morning. The general
    # local/national/global briefing rides `news_enabled`, not this.
    news_auto_fetch: bool = False
    # How many items each ask returns (per geographic scope in the general
    # briefing, and per topics/subject query). Editable by voice ("give me
    # 5 stories") and in web settings.
    news_items_per_ask: int = 3
    # Before 1.4.1, the household's place (city / region) for local news and
    # weather. Read once, at the first 1.4.1 boot, to fill the Home location
    # (Settings → Household; domovoi/home_location.py), which replaces it.
    # No longer editable or read after that; plugins' core_config.news_location
    # is the Home location's name.
    news_location: str = ""
    # Feed-discovery caps. When a free-form topic is added we query SearxNG,
    # probe the top result URLs for RSS autodiscovery, validate by parsing,
    # and attach up to this many feeds. Keeps a noisy topic from accreting
    # dozens of junk feeds.
    news_discovery_max_feeds: int = 4
    # How many SearxNG result URLs to probe for RSS per discovery run.
    news_discovery_max_probe: int = 8
    # News fetcher outer-loop cadence (seconds). The worker wakes on this
    # cadence and only actually fetches when the configured fetch hour has
    # arrived and it hasn't already run today. 15 min keeps the "did the
    # hour tick over" check cheap without a cron dependency.
    news_fetcher_loop_sec: float = 900.0

    # ─── Conversational chat mode (#8) ─────────────────────────────────
    # A wake-word-triggered open-mic conversation backed by a self-hosted
    # Letta agent on the LOCAL Ollama, distinct from default command mode
    # (which stays on the fast-path router). Only conversational turns hit
    # Letta; command latency is untouched. The whole feature is gated OFF
    # by default: when False, get_letta_client() returns the stub and the
    # ChatModeHandler's enter phrases are inert, so the core runs
    # exactly as before. Mirrors the radio_sdr_enabled "off until the
    # plumbing is present" pattern — flipping this on assumes the Letta
    # container is up (docker compose up letta) and the required Ollama
    # models are pulled. The LIVE path (real Letta client + local-model
    # tool-calling) is a documented SPIKE; see domovoi/README.md.
    chat_mode_enabled: bool = False
    # How long the Pi's open mic stays in chat mode without a fresh
    # utterance before the conversation auto-ends. A continuous open mic is
    # a hot mic; this bounds an abandoned chat so the satellite returns to
    # the wake-word gate instead of streaming room tone to Letta forever.
    chat_silence_timeout_sec: float = 30.0
    # Where the self-hosted Letta server listens. Its OWN container with
    # its OWN bundled Postgres+pgvector — do NOT point it at the
    # domovoi DB (that would self-manage a schema outside Flyway and
    # break the migration-only invariant). On Windows the container reaches
    # the native Ollama via host.docker.internal; this URL is how the
    # domovoi (on the host) reaches Letta.
    letta_base_url: str = "http://localhost:6283"
    # Shared secret for the Letta server (LETTA_SERVER_PASSWORD in the
    # compose service). Must match the container's env. Local-only;
    # Letta is never exposed off-LAN.
    letta_token: str = "domovoi-local"
    # Letta LLM handle for the conversational agent — routes both the chat
    # turns and the bridged tool-calls. qwen2.5:14b mirrors the tool-call
    # router model (strong schema adherence is what matters for the tool
    # bridge). Served by the native Windows Ollama via host.docker.internal.
    letta_model: str = "ollama/qwen2.5:14b"
    # Embedding handle for the Letta agent's archival/recall memory.
    # Embeddings are REQUIRED on self-hosted Letta — agent creation fails
    # without a working embedding config — so this must resolve to a model
    # the local Ollama has pulled (ollama pull nomic-embed-text).
    letta_embedding_model: str = "ollama/nomic-embed-text:latest"
    # Base URL a Letta TOOL (running inside Letta's own container sandbox) uses to
    # call BACK into the core for chat-mode tool execution — the
    # POST /v1/admin/chat-tool endpoint. From inside the Letta container the host
    # is reached at host.docker.internal (same as OLLAMA_BASE_URL), NOT localhost.
    letta_tool_callback_url: str = "http://host.docker.internal:6370"
    # The Ollama Letta's container uses (OLLAMA_BASE_URL in its compose
    # service, which reads this key from domovoi/.env; the core never does).
    # Blank = compose's own default, http://host.docker.internal:11434/v1,
    # the Ollama on the Docker host. provision.sh --ollama-url writes the
    # outside Ollama here by IP address: containers inside a Mac host's Lima
    # VM can't resolve host.lima.internal, and host.docker.internal there is
    # the VM, not the Mac (mac-installer Phase 0).
    letta_ollama_base_url: str = ""

    @model_validator(mode="after")
    def _apply_internet_profile(self) -> "Settings":
        """Fill each PROFILE_DEFAULTS field that nobody set by hand from the
        internet answer. Only when there IS an answer: unanswered, every
        field keeps its own default. "Set by hand" at boot is exactly
        ``model_fields_set`` — keys from the environment and from .env
        land there, commented .env lines don't. The value is written with
        object.__setattr__ so the filled value is NOT itself marked as
        set (a later dashboard save, a real setattr, is)."""
        answer = self.internet_access
        if not answer:
            return self
        for pd in PROFILE_DEFAULTS:
            if pd.name in self.model_fields_set:
                continue
            value = profile_value(pd, answer, self)
            if value is not None:
                object.__setattr__(self, pd.name, value)
        return self


settings = Settings()
# A line the file couldn't give doesn't fall to the open default: the
# remembered or careful value instead (domovoi/remembered_settings.py).
remembered_settings.apply(settings, _ENV_FILE)
# Under INTERNET_ACCESS=never, HF_HUB_OFFLINE=1 for this process (unless set
# by hand), before anything imports huggingface_hub (it reads it at import).
# Remembered so Settings → Privacy → Internet can tell a profile-set value from a
# hand-set one when it works out whether a restart is due.
HF_HUB_OFFLINE_SET_BY_PROFILE: bool = egress.apply_process_env()
