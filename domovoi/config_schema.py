"""Editable-config registry — the connective tissue for the web UI's
settings gear (Phase A of "edit domovoi configs from the web UI").

Each :class:`FieldSpec` names a real ``Settings`` field and layers
editing metadata on top: which UI group it shows under, whether it's a
``common`` knob or lives behind the folded ``advanced`` (danger) section,
how a change is APPLIED (the ``tier``), validation bounds, and a
human-readable tooltip explaining what changing it actually does.

The field's TYPE, DEFAULT, and CURRENT value are pulled from the live
``Settings`` object at request time — this registry only adds the
editability layer. A test asserts every ``name`` here is a real
``Settings.model_fields`` key so the two never drift.

Tiers — how a saved change takes effect:
  * ``hot``     — mutate the live ``settings`` singleton; the consumer
                  re-reads it per tick/per call, so it applies immediately.
  * ``reapply`` — mutate + poke the affected subsystem (reset the TTS
                  client, re-set the log level). Applies immediately.
  * ``restart`` — persisted to ``.env`` but NOT applied live (the value
                  is read once at startup). The API returns it in
                  ``restart_required`` and the UI shows a badge.

Internet: a field marked ``needs_internet`` (or a choice listed in
``needs_internet_choices``) is greyed in the dashboard with "needs
internet" when the household's internet answer is ``never``
(INTERNET_ACCESS, Settings → Privacy → Internet) — greyed, never hidden, so a
household can find it and change its mind. The answer itself is the
``internet_access`` row (its own group, "Internet", which the
Configuration tab shows as a single line pointing at Settings →
Internet). The fields whose DEFAULT follows the answer are listed in
``domovoi.config.PROFILE_DEFAULTS``.

Sections:
  * ``common``   — shown by default. Safe to tune.
  * ``advanced`` — folded behind a warning. Infra knobs (DB, ports,
                   paths, STT device) that can break the Domovoi server or
                   need manual reconciliation if set wrong.

Deliberately EXCLUDED: ``tts_piper_voice``. The
voice a satellite actually speaks is resolved from the Voices registry
table (managed on the Voices page; "Domovoi's voice" there picks among the
three Piper voices), not from these settings — editing them here would be
a silent no-op in normal operation.

Also deliberately EXCLUDED, and for a different reason: the two keys
that decide who may talk to this box and what it may reach out to —
``trusted_hosts`` (which Host headers are accepted) and
``outbound_allow_hosts`` (which otherwise-refused endpoints the server
may fetch, see ``domovoi/net_safety.py``). This registry is the ONLY way
a setting becomes writable over HTTP, so leaving them out is what makes
them server configuration rather than a request parameter: they are set
in the environment or ``.env`` by whoever owns the machine, and a
compromised dashboard session cannot widen either gate. Do not add
them here.

The same goes for ``wake_word_train_command`` and the trainer's
``WAKE_TRAINER_IMAGE`` / ``WAKE_TRAINER_DOCKER`` / volume names: what
they name is run by the core as its service user (a program, a Docker
image), so an HTTP write would be code execution. The dashboard's "Turn
on wake-word training" (``domovoi/wake_trainer_setup.py``) writes the
command itself, always the repo's own wrapper; the trainer's numbers
(samples, steps, CPUs, memory, time limit) are here.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Callable, Literal

from domovoi.config import (
    ADMIN_RELOAD_WINDOW_MAX_MIN,
    HOME_PROBLEMS_VISIBILITY_CHOICES,
    MEMORY_USE_CHOICES,
    MEMORY_USE_LABELS,
    QA_THINK_CHOICES,
    STT_DENOISE_LABELS,
    STT_DENOISE_MODES,
    MUSIC_LISTENS_KEEP_CHOICES,
    MUSIC_LISTENS_KEEP_LABELS,
    VOICE_HISTORY_KEEP_CHOICES,
    VOICE_HISTORY_KEEP_LABELS,
)
from domovoi.home_address import own_search_address_problem

Tier = Literal["hot", "reapply", "restart"]
Section = Literal["common", "advanced"]
FieldType = Literal["int", "float", "bool", "str", "choice"]


#: A quiet-hours clock time, "HH:MM" 24-hour (domovoi/quiet_hours.py).
QUIET_CLOCK_PATTERN = r"([01]\d|2[0-3]):[0-5]\d"


def _media_dir_problem(value: str) -> str | None:
    """music_dir / videos_dir: the folder must be there and readable by the
    service user on a Linux server; on the Windows install it isn't a path
    to edit here at all (domovoi/media_folders.py)."""
    from domovoi.media_folders import linux_dir_problem

    return linux_dir_problem(value)


def _videos_dir_problem(value: str) -> str | None:
    from domovoi.media_folders import linux_dir_problem

    return linux_dir_problem(value, made_in_home=True)


@dataclass(frozen=True)
class FieldSpec:
    name: str                       # must be a Settings.model_fields key
    label: str
    group: str
    help: str                       # tooltip — what changing it impacts
    type: FieldType
    section: Section = "common"
    tier: Tier = "hot"
    min: float | None = None
    max: float | None = None
    choices: list[str] | None = None
    # choice fields: what the dashboard shows for each value, when the raw
    # value isn't words a person would pick ("greeting" → "Spoken greeting,
    # then listen"). The value stored and validated is still the choice.
    choice_labels: dict[str, str] | None = None
    unit: str | None = None
    pattern: str | None = None      # str fields: full-match regex the value must satisfy
    pattern_help: str | None = None  # the user-facing "expected ..." when it doesn't
    # str fields: a further rule a pattern can't say; returns the sentence
    # to show when a non-empty value breaks it, None when it is fine.
    check: Callable[[str], str | None] | None = None
    # Greyed with "needs internet" in the dashboard when the internet
    # answer is "never": the whole field, or only these choice values.
    needs_internet: bool = False
    needs_internet_choices: tuple[str, ...] = ()
    # int/float fields: how far one press of an arrow key (or a spinner
    # click) moves the value. None = :func:`effective_step` picks one from
    # the range. Typing is never held to it: any value inside min..max saves.
    step: float | None = None
    # "slider": the dashboard draws a range slider (min at the left end, max
    # at the right) with the number beside it. Needs min, max and
    # ``slider_labels`` — what the LEFT and RIGHT ends actually do, in words
    # ("more sensitive", "fewer false wakes"). None = a number box.
    widget: Literal["slider"] | None = None
    slider_labels: tuple[str, str] | None = None
    # Extra words the dashboard's settings search finds this field by, when
    # they aren't in its label ("town", "weather"). Optional; sent as
    # ``keywords`` with every field the config reads return.
    keywords: tuple[str, ...] = ()

    @property
    def secret(self) -> bool:
        """Whether this field's VALUE is a credential (see
        :data:`SECRET_SETTING_NAMES`). Derived from the name rather than
        declared per row, so a secret added to the registry later is
        masked without anyone having to remember a flag."""
        return is_secret_setting(self.name)

    @property
    def write_only(self) -> bool:
        """Whether the dashboard may only WRITE this value (see
        :data:`WRITE_ONLY_SETTING_NAMES`): never read back, to anyone."""
        return is_write_only_setting(self.name)


# Settings whose VALUE is a credential, whether or not they are editable
# from the dashboard: the config read masks these for every caller but a
# live admin Bearer (the plugin config bridge masks its own
# ``kind="secret"`` fields the same way). Listed by settings name so a
# field that is not in the editable registry today is still recognized if
# it is added later.
SECRET_SETTING_NAMES: frozenset[str] = frozenset(
    {
        "database_url",      # carries the Postgres password
        "acoustid_api_key",  # third-party API key
        "letta_token",       # chat-agent server token
        "lookup_brave_key",  # third-party API key (Settings → Search)
        "llm_api_key",       # the other model server's key (Models page)
    }
)


def is_secret_setting(name: str) -> bool:
    """True when ``name`` names a settings value that must never be read
    back to anything short of an admin Bearer."""
    return name in SECRET_SETTING_NAMES


# Secrets the dashboard WRITES and never reads back, to anyone: the config
# read says whether one is set (the mask, and ``is_set``), never what it
# is, even to a live admin Bearer, and leaves the row out altogether for a
# caller who isn't an admin (the pre-setup LAN grace). A key pasted into a
# browser once has no reason to travel back to one. A subset of the
# secrets above; the database URL stays readable to an admin Bearer, who
# edits it in place.
WRITE_ONLY_SETTING_NAMES: frozenset[str] = frozenset(
    {"acoustid_api_key", "lookup_brave_key", "llm_api_key"}
)


def is_write_only_setting(name: str) -> bool:
    """True when ``name`` is a secret the config read never returns."""
    return name in WRITE_ONLY_SETTING_NAMES


def mask_secret(value: object) -> str:
    """What a secret's value reads as when the caller may not see it.
    Matches the plugin config bridge's wording so the settings page shows
    one convention."""
    return "•••• set" if value not in (None, "") else "not set"


# Ollama's ``keep_alive`` syntax: a Go duration ("24h", "90m", "1h30m",
# "500ms"), a bare number of seconds, "-1" (any negative) for forever, "0"
# to unload immediately. Blank is also valid — it means "don't send it".
# Validated here because a value Ollama can't parse would fail EVERY chat
# call, and pydantic doesn't validate on assignment (see coerce_and_validate).
OLLAMA_KEEP_ALIVE_PATTERN = (
    r"\s*(?:-?\d+(?:\.\d+)?|-?(?:\d+(?:\.\d+)?(?:ns|us|µs|ms|s|m|h))+)?\s*"
)


# Every value the dashboard offers for ``whisper_compute_type``: "auto"
# plus CTranslate2's own compute types. Which of them a device can run is
# checked as a pair with ``whisper_device`` on save
# (domovoi/clients/whisper.py ``compute_pair_problem``), not here — a
# single field can't know the other half.
WHISPER_COMPUTE_TYPE_CHOICES = (
    "auto", "int8", "int8_float32", "int8_float16", "int8_bfloat16",
    "int16", "float16", "bfloat16", "float32",
)


# Order here is the display order within each group.
EDITABLE_FIELDS: list[FieldSpec] = [
    # ─── Internet (its own tab: Settings → Privacy → Internet) ───────────────────
    FieldSpec(
        "internet_access", "Will this box use the internet?", "Internet",
        "Yes, always: the online extras are on (web answers, finding "
        "artists by the names people say, podcast downloads) and pause "
        "by themselves when the internet drops. Sometimes: small lookups "
        "run whenever the internet is up; big automatic downloads stay "
        "off. No: Domovoi never contacts the internet, and the online "
        "extras are greyed with 'needs internet'. The answer only sets "
        "DEFAULTS — anything you set by hand wins. Your voice never "
        "leaves this box on any answer. Applies immediately; a few "
        "defaults follow after a restart.",
        "choice", tier="reapply",
        choices=["always", "sometimes", "never"],
        choice_labels={"always": "Yes, always", "sometimes": "Sometimes",
                       "never": "No, keep everything in the house"},
    ),
    # ─── Identity ──────────────────────────────────────────────────────
    FieldSpec(
        "bot_name", "Bot name", "Identity",
        "What the assistant calls itself in responses (NOT the wake word — "
        "that's trained per room). Takes effect after a restart.",
        "str", tier="restart",
    ),
    FieldSpec(
        "log_level", "Log level", "Identity",
        "How verbose the Domovoi server log is. DEBUG is very noisy (every "
        "frame/turn); INFO is the normal level; WARNING/ERROR quiet it down.",
        "choice", tier="reapply",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
    ),

    # ─── Dashboard ─────────────────────────────────────────────────────
    # Read by the web page only. 'hot' holds for the web process too: it
    # reads the live value from the core's /v1/admin/snapshot (polled every
    # 1.5 s), not from its own settings copy, which a save leaves stale.
    FieldSpec(
        "home_problems_visibility", "Problems on Home", "Dashboard",
        "Who sees the 'needs attention' rows on the dashboard's Home page. "
        "everyone: household members see the problems that explain what they "
        "notice (a room offline, speech recognition off, a plugin that failed) "
        "and you see all of them. summary: household members see one neutral "
        "line saying something needs the admin. admins: only a signed-in admin "
        "sees any. A shared screen never shows more than the summary line. "
        "Applies immediately.",
        "choice", tier="hot", choices=list(HOME_PROBLEMS_VISIBILITY_CHOICES),
    ),

    # ─── Updates ───────────────────────────────────────────────────────
    # The About & updates card owns this checkbox (the Configuration list
    # leaves the group out; Settings search lands on the card). 'hot': the
    # update-notice worker and the notice read look at it every time.
    FieldSpec(
        "update_auto_check", "Check for updates by itself", "Updates",
        "Look for a new signed Domovoi release once a day and when Domovoi "
        "starts, and say so on Home and in About & updates. Only when the "
        "house's internet setting is Yes. It never installs anything by "
        "itself. Off = Domovoi looks only when someone presses Check for "
        "updates. Applies immediately.",
        "bool", tier="hot", keywords=("update", "updates", "release", "new version", "automatic"),
    ),

    # ─── Models (LLM role slots) ───────────────────────────────────────
    # Managed richly on the Models page; also editable here. 'reapply' tier:
    # Ollama swaps models per-request, so clearing the cached client
    # (reset_ollama_client) is enough — no server restart, unlike
    # Whisper (whisper_model is 'restart', loaded once at boot).
    # The household's AI switch comes first: Settings → Chat & AI → Models shows it as
    # its own card (web/static/models.jsx), and with it off the model rows
    # below have nothing to do.
    FieldSpec(
        "ai_features", "AI chat and questions", "Models",
        "On: Domovoi answers questions, understands commands said in your "
        "own words, summarises your news briefing, and the dashboard and "
        "app have Chat. Off: nothing uses the AI models. Voice commands "
        "still work on their usual phrases (timers, music, the clock, "
        "intercom, notes, news headlines and more), and so do speech "
        "recognition, the voices and the wake word; a question gets 'I'm "
        "set up for home commands', and Chat is hidden. Turning it on needs "
        "the AI models (Settings → Chat & AI → Models offers to download them). "
        "Applies immediately.",
        "bool", tier="reapply",
    ),
    FieldSpec(
        "ollama_model", "Q&A model", "Models",
        "The Ollama model for conversational Q&A ('tell me a joke' fallthrough). "
        "Fast + cheap matters more than schema strength here. Applies immediately "
        "(the next question uses it); it must already be pulled.",
        "str", tier="reapply",
    ),
    FieldSpec(
        "ollama_tool_model", "Tool-routing model", "Models",
        "The Ollama model that routes voice commands to handlers via tool-calls. "
        "Strong schema adherence is what matters here. Applies immediately; it "
        "must already be pulled.",
        "str", tier="reapply",
    ),
    FieldSpec(
        "ollama_tool_think", "Tool model thinks first", "Models",
        "Let the tool-routing model emit reasoning tokens before it answers "
        "(only affects models that have a thinking mode). Routing is the "
        "latency-critical step of every non-fast-path turn, so this is OFF by "
        "default — leave it off on a CPU host. Ignored by models without a "
        "thinking mode. Applies immediately.",
        "bool", tier="reapply",
    ),
    FieldSpec(
        "ollama_qa_think", "Q&A model thinks first", "Models",
        "Whether the Q&A model may emit reasoning tokens before it answers. "
        "'default' sends nothing and leaves it to the model, so a hybrid "
        "model such as qwen3 reasons before every answer; 'false' makes it "
        "answer straight away (the right choice on a CPU host); 'true' asks "
        "it to reason. Ignored by models without a thinking mode. Applies "
        "immediately.",
        "choice", tier="reapply", choices=list(QA_THINK_CHOICES),
    ),
    FieldSpec(
        "ollama_num_ctx", "Q&A context window", "Models",
        "The context window (in tokens) Ollama gives the Q&A model and the "
        "text chat. 8192 by default. 0 sends nothing and lets Ollama choose, "
        "which on a machine with big graphics cards can be very large and "
        "push the voice models out of memory, so every turn waits for one to "
        "load. Bigger remembers more of a conversation but uses more memory "
        "while the model is loaded. If one model serves "
        "both roles, set this and the tool-routing window to the same value, "
        "or Ollama reloads the model every time it switches. On a 24 GB "
        "server without a graphics card, setting both windows to 4096 leaves "
        "room for two requests at once (8192 gives one). Applies "
        "immediately to voice; the text chat picks it up when the dashboard "
        "restarts.",
        "int", tier="reapply", min=0, max=262144, step=1024,
    ),
    FieldSpec(
        "ollama_tool_num_ctx", "Tool-routing context window", "Models",
        "The context window (in tokens) Ollama gives the tool-routing model. "
        "8192 by default. 0 sends nothing and lets Ollama choose, which on a "
        "machine with big graphics cards can be very large and push the "
        "voice models out of memory. The routing prompt lists every "
        "command's tool description and grows with each plugin; if routing "
        "gets worse as plugins are added, try a bigger window. If one model "
        "serves both roles, set this and the Q&A context window to the same "
        "value, or Ollama reloads the model every time it switches. Uses more "
        "memory while the model is loaded: on a 24 GB server without a "
        "graphics card, setting both windows to 4096 leaves room for two "
        "requests at once (8192 gives one). Applies immediately.",
        "int", tier="reapply", min=0, max=262144, step=1024,
    ),
    FieldSpec(
        "ollama_vision_model", "Vision model", "Models",
        "The vision-capable Ollama model the text-chat surface uses when a "
        "message carries images. Applies immediately; it must already be "
        "pulled.",
        "str", tier="reapply",
    ),
    FieldSpec(
        "ollama_vision_num_ctx", "Vision context window", "Models",
        "The context window (in tokens) Ollama gives the text chat when a "
        "message carries pictures. Each picture takes about 1,100 tokens, so "
        "four in one message need more than Ollama's usual 4096. 0 uses the "
        "Q&A context window (do that when one model is both the vision and "
        "the Q&A model, or Ollama reloads it between the two). Uses more "
        "memory while the vision model is loaded. The text chat picks it up "
        "when the dashboard restarts.",
        "int", tier="restart", min=0, max=262144, step=1024,
    ),
    FieldSpec(
        "ollama_chat_num_predict", "Chat reply length limit", "Models",
        "The longest reply the text chat asks for, in tokens (about three "
        "quarters of a word each), for typed messages and pictures alike. A "
        "reply that reaches it stops with a note, so a model that starts "
        "repeating itself can't run on until its memory is full. 2048 (about "
        "1,500 words) leaves room for any real answer. 0 means no limit. The "
        "text chat picks it up when the dashboard restarts.",
        "int", tier="restart", min=0, max=32768, step=256,
    ),
    # Memory use (1.6.0, domovoi/smart_memory.py). Shown as its own card in
    # Settings -> System -> Health; listed here so the one write path (and
    # its admin-security gate) saves it. Hot in the core (read at every
    # model call); the web reads the live value from the core's snapshot.
    FieldSpec(
        "memory_use", "Memory use", "Models",
        "How long Domovoi keeps its AI models loaded. Smart (recommended): "
        "ready during the hours your household usually talks to it, and the "
        "memory is freed at other times; the first answer after a quiet "
        "spell can take a few seconds longer. Always ready: the models stay "
        "loaded all the time, for the fastest answers and the most memory. "
        "Lowest memory: the models are freed a couple of minutes after each "
        "answer, so answers after a pause start more slowly. Applies "
        "immediately.",
        "choice", tier="reapply", choices=list(MEMORY_USE_CHOICES),
        choice_labels=dict(MEMORY_USE_LABELS),
        keywords=("ram", "vmmem", "keep alive", "unload", "smart", "always ready", "lowest memory"),
    ),
    FieldSpec(
        "ollama_keep_alive", "Keep models loaded for (Always ready)", "Models",
        "How long Ollama keeps a model in memory after its last request when "
        "Memory use is Always ready, and the most Smart or Lowest memory ever "
        "asks for. "
        "Ollama's own default is only 5 minutes, so on a CPU host the models "
        "unload between sporadic questions and the next one pays a cold start "
        "of up to a minute (model load plus the tool-schema prefill). Use an "
        "Ollama duration: '24h', '90m', a bare number of seconds, '-1' to keep "
        "them loaded until Ollama restarts, '0' to unload after every reply. "
        "Leave blank to let the Ollama server's own setting govern in Always "
        "ready. Applies immediately.",
        "str", section="advanced", tier="reapply",
        pattern=OLLAMA_KEEP_ALIVE_PATTERN,
        pattern_help="expected an Ollama duration such as 24h, 90m, -1 or 0",
    ),
    FieldSpec(
        "ollama_tool_keep_alive", "Keep tool-routing model loaded for", "Models",
        "The same as 'Keep models loaded for', for the tool-routing model "
        "alone. Leave blank to use that setting. Ignored when one model "
        "serves both roles. Applies immediately.",
        "str", section="advanced", tier="reapply",
        pattern=OLLAMA_KEEP_ALIVE_PATTERN,
        pattern_help="expected an Ollama duration such as 24h, 90m, -1 or 0",
    ),
    FieldSpec(
        "ollama_warmup", "Load models ahead of time", "Models",
        "Load the tool-routing and Q&A models into Ollama when Domovoi "
        "starts and after any model, keep-alive or context-window change, "
        "so the first question after a restart doesn't wait for them (up to "
        "a minute on a CPU host). Turn off to load them on first use.",
        "bool", tier="hot",
    ),
    FieldSpec(
        "ollama_parallel", "Answers at once", "Models",
        "How many requests the AI models answer at the same time. Spoken "
        "questions always go first, then typed chat, then background work "
        "such as stories and photo descriptions. Automatic decides from this "
        "server's free memory and processor and checks again every few "
        "minutes; each extra answer at once needs about 1.2 GB more memory. "
        "1, 2 or 3 fixes the number. A new number restarts the AI models "
        "while nothing is asking them anything.",
        "choice", tier="hot",
        choices=["auto", "1", "2", "3"],
        choice_labels={"auto": "Automatic", "1": "1 at a time", "2": "2 at once", "3": "3 at once"},
        keywords=("parallel", "concurrent", "queue", "at once", "simultaneous"),
    ),
    FieldSpec(
        "ollama_cold_start_notice", "Say \"one moment\" when an answer is slow", "Models",
        "When a spoken question has waited about 3 seconds with no answer "
        "yet, say a short line instead of staying silent: \"Just a moment, "
        "I'm getting ready\" while a model loads, \"One moment\" otherwise. "
        "Once per question.",
        "bool", tier="hot",
    ),

    # ─── Voice & speech ────────────────────────────────────────────────
    FieldSpec(
        "tts_engine", "TTS engine", "Voice & speech",
        "Preferred text-to-speech engine. 'piper' (the default) = "
        "Domovoi's local neural voices, nothing leaves your network. "
        "'system' = the OS's own synthesizer (SAPI on Windows, say on "
        "macOS, espeak-ng on Linux when you installed it), robotic. "
        "Falls through to the other if the preferred one fails. (The "
        "Microsoft Edge online voices were dropped in October 2026.)",
        "choice", tier="reapply", choices=["piper", "system"],
    ),
    FieldSpec(
        "tts_speed", "Speaking rate", "Voice & speech",
        "How fast the bot talks. 1.0 = normal, 1.2 = a bit quicker, 0.9 = "
        "a bit slower. Applies to the next thing it says.",
        "float", tier="reapply", min=0.5, max=2.0, step=0.05, widget="slider",
        slider_labels=("slower", "faster"),
    ),
    FieldSpec(
        "quiet_hours_enabled", "Quiet hours", "Voice & speech",
        "Between the times below, Domovoi won't speak announcements in the "
        "rooms, like a low battery or a printer problem. Alarms, timers and "
        "reminders still ring, and it still answers when you ask it "
        "something. Each room can keep its own hours or turn them off in its "
        "Settings tab. Applies immediately.",
        "bool", tier="hot",
    ),
    FieldSpec(
        "announce_chime_enabled", "Chime before announcements", "Voice & speech",
        "Play a short two-note chime before an announcement or a broadcast "
        "speaks in a room (intercom, Broadcast, timers, plugin "
        "announcements), so people catch the first words. Normal answers "
        "never get it. Applies to the next announcement.",
        "bool", tier="hot",
    ),
    FieldSpec(
        "quiet_hours_start", "Quiet hours start", "Voice & speech",
        "When quiet hours begin, on the server's clock (24-hour, e.g. 22:00). "
        "Applies immediately.",
        "str", tier="hot", pattern=QUIET_CLOCK_PATTERN, pattern_help="a time like 22:00",
    ),
    FieldSpec(
        "quiet_hours_end", "Quiet hours end", "Voice & speech",
        "When quiet hours end (24-hour, e.g. 07:00). Earlier than the start "
        "means the next morning. Applies immediately.",
        "str", tier="hot", pattern=QUIET_CLOCK_PATTERN, pattern_help="a time like 07:00",
    ),

    # ─── Voice profiles (speaker ID) ───────────────────────────────────
    FieldSpec(
        "voice_profile_match_threshold", "Match strictness", "Voice profiles",
        "How close a voice must match an enrolled profile to be recognized "
        "as that person. Higher = stricter (fewer wrong IDs, but more "
        "'who's speaking?'); lower = looser (more IDs, more mistakes).",
        "float", min=0.5, max=0.95, step=0.01, widget="slider",
        slider_labels=("names people more readily", "fewer wrong names"),
    ),
    FieldSpec(
        "voice_profile_match_margin", "Match margin", "Voice profiles",
        "When a voice is close to two people, how far ahead of the other "
        "the best one must be before the bot names anyone. Closer than "
        "this and it says it isn't sure instead of guessing. Raise it if "
        "two people keep getting mixed up.",
        "float", min=0.0, max=0.3, step=0.01, widget="slider",
        slider_labels=("guesses between close voices", "says it isn't sure more often"),
    ),
    FieldSpec(
        "voice_profile_drift_reenroll_after", "Learn a room after",
        "Voice profiles",
        "After this many confident recognitions in a row in a room where "
        "someone has no voice sample yet, that clip is saved as their "
        "sample for the room (one per room). Borderline or close-call "
        "recognitions are never saved. Higher = more conservative.",
        "int", min=1, max=10, widget="slider",
        slider_labels=("learns a room sooner", "learns more cautiously"),
    ),
    FieldSpec(
        "voice_profile_soft_tier_sec", "Recent-speaker window", "Voice profiles",
        "If a known speaker was heard within this many seconds, the bot is "
        "more relaxed about re-confirming who they are. Raising it means it "
        "trusts a recent identification for longer.",
        "int", min=60, max=86400, unit="sec", step=60,
    ),

    # ─── Conversation & memory ─────────────────────────────────────────
    FieldSpec(
        "session_recent_turns_cap", "Conversation memory", "Conversation",
        "How many recent turns (each question and each answer counts as one) "
        "are fed to the LLM as context. Past this, the older half is dropped "
        "in one go, so a conversation carries between half this and this "
        "many — cutting in halves lets the model reuse its cached reading of "
        "the conversation between cuts. Higher = it remembers more of the "
        "conversation, at the cost of more tokens and a little latency.",
        "int", min=2, max=50, unit="turns", step=2, widget="slider",
        slider_labels=("remembers less, answers faster", "remembers more of the chat"),
    ),
    FieldSpec(
        "memory_extractor_min_confidence", "Memory confidence floor",
        "Conversation",
        "Minimum confidence before the bot saves a long-term fact it inferred "
        "about you (a preference, a name). Higher = fewer but surer memories; "
        "lower = it remembers more, including shakier guesses.",
        "float", min=0.3, max=0.95, step=0.05, widget="slider",
        slider_labels=("remembers more", "fewer, surer memories"),
    ),

    # ─── Privacy ───────────────────────────────────────────────────────
    # Edited in Settings → Privacy → Keep voice history (1.5.0); People →
    # Voice history and System → Advanced → Privacy show it and link there
    # (domovoi/voice_history.py). 'reapply': a save prunes at once.
    FieldSpec(
        "voice_history_keep", "Keep voice history", "Privacy",
        "How long Domovoi keeps what people say to it and what it answered: "
        "the Conversations and Sessions tabs, the routing log behind them, "
        "each room's short-term conversation, and the room devices' logs kept "
        "on this server. Anything older is deleted once a day, and right "
        "away when you save. Forever keeps it all. Memories, voice samples, "
        "notes, timers, the music played and chat threads are not affected.",
        "choice", tier="reapply",
        choices=list(VOICE_HISTORY_KEEP_CHOICES),
        choice_labels=dict(VOICE_HISTORY_KEEP_LABELS),
    ),
    # Also on Settings → Privacy → Listening history, beside "Delete all
    # listening history" (domovoi/music_listens.py). 'reapply': a save
    # prunes at once.
    FieldSpec(
        "music_listens_keep", "Keep listening history", "Privacy",
        "How long Domovoi keeps the songs each room, browser and phone "
        "played, and who they were played for. Up next learns from it. "
        "Anything older is deleted every few hours, and right away when "
        "you save. Don't keep records nothing and deletes what is kept; "
        "Up next then picks from the library alone.",
        "choice", tier="reapply",
        choices=list(MUSIC_LISTENS_KEEP_CHOICES),
        choice_labels=dict(MUSIC_LISTENS_KEEP_LABELS),
    ),

    # ─── Search (Settings → Chat & AI → Search; domovoi/lookup_web.py) ──
    # All 'hot': every lookup reads them when it runs.
    FieldSpec(
        "lookup_always_allow", "Always allow internet", "Search",
        "Off (the default): before a chat looks something up on the "
        "internet, it shows what it would send and where, and asks: allow "
        "once, allow in this chat, or not now. On: chats look things up "
        "without asking. Domovoi's own manual and your offline library are "
        "always searched without asking; nothing goes online while the "
        "internet answer is No.",
        "bool", tier="hot",
    ),
    FieldSpec(
        "lookup_source_order", "Search order", "Search",
        "The order Domovoi reads its sources in, by name, separated by "
        "commas (Settings → Chat & AI → Search sets it for you). Empty: "
        "your offline sources first, then Wikipedia and Wikidata, then the "
        "open web.",
        "str", tier="hot",
        pattern=r"[A-Za-z0-9._\- ,]{0,400}",
        pattern_help="expected source names separated by commas",
    ),
    FieldSpec(
        "lookup_own_search", "Use your own search", "Search",
        "Where open-web lookups go: this server's search helper, your own "
        "SearXNG address, or Brave Search with your own key. Wikipedia is "
        "still read first; a search that fails says so and falls back to "
        "Wikipedia.",
        "choice", tier="hot", needs_internet=True,
        choices=["", "searxng", "brave"],
        choice_labels={"": "This server's search helper", "searxng": "Your own SearXNG",
                       "brave": "Brave Search (your key)"},
    ),
    FieldSpec(
        "lookup_own_searxng_url", "Your SearXNG address", "Search",
        "The address of a SearXNG you run, with its JSON output turned on "
        "(search.formats: json), for example http://192.168.1.20:8888. "
        "Plain http:// only for an address on your home network; anywhere "
        "else it must be https://. "
        "Used when 'Use your own search' is Your own SearXNG.",
        "str", tier="hot", needs_internet=True,
        pattern=r"(https?://[^\s]{1,300})?",
        pattern_help="expected an address starting with http:// or https://",
        check=own_search_address_problem,
    ),
    FieldSpec(
        "lookup_brave_key", "Brave Search key", "Search",
        "Your own Brave Search API key, from Brave's API dashboard. Brave "
        "charges for searches after its monthly free credit, and its terms "
        "don't let you share a key or store results. Once saved it is never "
        "shown again, only whether one is set; it goes only to Brave.",
        "str", tier="hot", needs_internet=True,
        pattern=r"[A-Za-z0-9_\-]{0,128}",
        pattern_help="expected the key alone, with no spaces or other words",
    ),

    # ─── Library ───────────────────────────────────────────────────────
    # Write-only (WRITE_ONLY_SETTING_NAMES): the read says set / not set,
    # never the key. 'hot' because the enricher reads it at every lookup
    # (library_enricher._enrich_via_acoustid, provider_available); song
    # recognition itself (LIBRARY_ENRICHER_ENABLED, restart-tier) may follow
    # it — a save lists it in restart_required when its next boot changes.
    FieldSpec(
        "acoustid_api_key", "AcoustID key", "Library",
        "The key song recognition uses to ask AcoustID what a badly tagged "
        "song is. A free APPLICATION key from acoustid.org/new-application, "
        "not the user API key on your AcoustID profile (AcoustID refuses "
        "that one for lookups). Once saved it is never shown again, only "
        "whether one is set; clear it to stop using AcoustID. Applies at "
        "once. Where song recognition is off only because there was no key, "
        "it turns on after a restart; it never turns on when the internet "
        "answer is No or you turned it off.",
        "str", tier="hot",
        pattern=r"[A-Za-z0-9._\-]{0,128}",
        pattern_help="expected the key alone, with no spaces or other words",
    ),
    FieldSpec(
        "library_enricher_acoustid_min_score", "AcoustID match floor", "Library",
        "Minimum fingerprint-match score to accept metadata (artist/album) "
        "the enricher pulls for a local track. Higher = only confident "
        "matches are written; lower risks wrong tags.",
        "float", min=0.5, max=1.0, step=0.05, widget="slider",
        slider_labels=("accepts more matches", "only confident matches"),
    ),
    FieldSpec(
        "media_plays_retention_days", "Play-history retention", "Library",
        "How long each room's 'Recently played' history is kept before "
        "the pruner deletes old rows. 0 = keep forever.",
        "int", min=0, max=3650, unit="days", step=1,
    ),
    FieldSpec(
        "music_match_enabled", "Match names by sound", "Library",
        "Match a spoken 'play …' against your library by how names sound, "
        "so 'suicide boys' finds $uicideboy$ and 'generation' finds "
        "GENER8ION, before the plain text search. Off = the plain text "
        "search only. Applies immediately.",
        "bool", tier="hot",
    ),
    FieldSpec(
        "music_choice_enabled", "Ask 'did you mean…?'", "Library",
        "When a spoken name is a close but not a sure match, ask 'did you "
        "mean …?' and wait for yes, no, or the right name. Off = such "
        "requests go to the plain text search instead. Applies immediately.",
        "bool", tier="hot",
    ),
    FieldSpec(
        "lyrics_search_enabled", "Find songs by their words", "Library",
        "Play or name a song from words in its lyrics: 'play the song that "
        "goes …', 'what's the song that goes …', and — when 'play …' finds "
        "nothing by that name — the words as a lyric. Uses the lyrics Domovoi "
        "has for your songs (.lrc files, the songs' own tags, LRCLIB). Off = "
        "those requests say it's turned off, and 'play …' never looks in "
        "lyrics. Applies immediately.",
        "bool", tier="hot",
    ),
    FieldSpec(
        "music_alias_fetch_enabled", "Look up other names on MusicBrainz", "Library",
        "Fetch the spoken names people use for your artists (e.g. 'Dead "
        "Mouse' for deadmau5) from MusicBrainz. Sends artist names from your "
        "library to musicbrainz.org — including names read from 'Artist - "
        "Title' file names of untagged files — one request a second (about "
        "an hour and a half the first time for ~2,000 artists, then only new "
        "artists), and only while the server is online. Legal names are "
        "filtered out. Off by default. Applies immediately.",
        "bool", tier="hot", needs_internet=True,
    ),
    FieldSpec(
        "lyrics_lrclib_enabled", "Synced lyrics from LRCLIB", "Library",
        "Look up lyrics, with their timing, on LRCLIB (lrclib.net) for songs "
        "that have no timed lyrics of their own, so the players can follow "
        "along line by line. Sends each such song's title, artist, album and "
        "length — about one request a second (several hours the first time "
        "for 5,000 songs, about a night, longer when LRCLIB asks it to slow "
        "down), and asks again after a few weeks about songs it didn't have — "
        "only while the server is online. Lyrics in .lrc files and in the "
        "songs' own tags are used either way. Also checks a guessed song "
        "when you ask for one by words your lyrics don't have (sends the "
        "guessed title and artist, not your words). Follows the internet "
        "answer unless you set it. Applies immediately.",
        "bool", tier="hot", needs_internet=True,
    ),
    FieldSpec(
        "lyrics_write_lrc", "Save lyrics as .lrc files", "Library",
        "Save LRCLIB's timed lyrics as a .lrc file next to the song (same "
        "name), so other players can show them too — only when the song has no "
        ".lrc yet (one named 'Artist - Title' counts too). Domovoi never "
        "changes or deletes a .lrc you made, and yours is always the one "
        "shown; it updates only the ones it wrote, and leaves alone one you "
        "edit or delete. Only while 'Synced lyrics from LRCLIB' is on. "
        "Applies immediately.",
        "bool", tier="hot", needs_internet=True,
    ),
    FieldSpec(
        "music_similar_artists_enabled", "Similar artists from the internet", "Library",
        "Ask ListenBrainz (listenbrainz.org) which artists are like the ones "
        "in your library, so Up next can play 'similar to …' songs you already "
        "have. Sends only the MusicBrainz ids of your library's artists (public "
        "catalogue numbers, no names, nothing you played) — one request a "
        "second, about 10 minutes the first time for 600 artists, then each "
        "artist again after 90 days — and only while the server is online. "
        "Up next never waits on it: it uses what was already fetched. Off = "
        "no requests, and what was fetched is deleted. Follows the internet "
        "answer (on for Yes) unless you set it. Applies immediately.",
        "bool", tier="hot", needs_internet=True,
    ),
    FieldSpec(
        "music_popularity_enabled", "Song popularity from the internet", "Library",
        "Ask ListenBrainz (listenbrainz.org) how often songs in your library "
        "are played around the world, so Up next leans a little toward an "
        "artist's well-known songs (your own taste still counts more). Sends "
        "only the MusicBrainz ids of songs that have one (100 songs a request: "
        "about a minute the first time for 6,000 songs, then again after 30 "
        "days), only while the server is online. Up next never waits on it. "
        "Off = no requests, and what was fetched is deleted. Follows the "
        "internet answer (on for Yes and Sometimes) unless you set it. "
        "Applies immediately.",
        "bool", tier="hot", needs_internet=True,
    ),
    FieldSpec(
        "library_cover_art_enabled", "Cover art from the Cover Art Archive", "Library",
        "For songs Domovoi has identified (song recognition, a 'Needs review' "
        "choice, or the file's own MusicBrainz id), fetch the album's front "
        "cover from the Cover Art Archive (coverartarchive.org) and write it "
        "into the MP3 or FLAC file; other kinds of file show it from Domovoi's "
        "own copy. Sends the album's MusicBrainz id, about one request a "
        "second, only while the server is online. A file's own pictures are "
        "kept so Undo puts them back; folder images (cover.jpg) are never "
        "touched. Follows the internet answer unless you set it. Applies "
        "immediately.",
        "bool", tier="hot", needs_internet=True,
    ),
    FieldSpec(
        "library_cover_art_mode", "Cover art: which files", "Library",
        "Replace existing art: the archive's cover replaces the picture a file "
        "has (Undo puts the file's own back). Only add missing art: only "
        "files with no picture of their own and no cover image in their "
        "folder get one. Applies immediately.",
        "choice", tier="hot", choices=["replace", "add_missing"],
        choice_labels={"replace": "Replace existing art", "add_missing": "Only add missing art"},
        needs_internet=True,
    ),
    FieldSpec(
        "music_match_play_threshold", "Play-without-asking score", "Library",
        "How sure (0-1) a sound match must be to play without asking. "
        "Lower = fewer questions and more wrong songs. Measured at 0.90; "
        "change it only on purpose. Applies immediately.",
        "float", section="advanced", tier="hot", min=0.8, max=1.0, step=0.01,
    ),
    FieldSpec(
        "music_match_ask_threshold", "Ask-first score", "Library",
        "How sure (0-1) a sound match must be to be offered as 'did you "
        "mean …?'. Below it the plain text search runs. Lower = more "
        "questions about things you don't have. At or above the play score "
        "= never ask. Measured at 0.75. Applies immediately.",
        "float", section="advanced", tier="hot", min=0.5, max=1.0, step=0.01,
    ),

    # ─── Drop-in (live room-to-room audio) ─────────────────────────────
    FieldSpec(
        "dropin_enabled", "Enable drop-in", "Drop-in",
        "Master switch for the two-way live-audio 'drop in on the <room>' "
        "feature. Off = the handler and admin endpoints refuse.",
        "bool",
    ),
    FieldSpec(
        "dropin_accept_mode", "Accept mode", "Drop-in",
        "How a target room accepts: 'auto' opens its mic immediately "
        "(Alexa-style); 'confirm' prompts the target to say yes first "
        "when the call was asked for out loud; 'ring' prompts it for "
        "every caller, including the dashboard and a phone, so nothing "
        "opens until someone in that room answers.",
        "choice", choices=["auto", "confirm", "ring"],
    ),
    FieldSpec(
        "dropin_ring_timeout_sec", "Ring timeout", "Drop-in",
        "How long a call waits for the asked room to answer. A phone "
        "stops ringing after this, and the room's yes to that ask stops "
        "connecting soon after (confirm and ring modes).",
        "float", min=5.0, max=300.0, unit="sec", step=5, widget="slider",
        slider_labels=("gives up sooner", "rings longer"),
    ),
    FieldSpec(
        "dropin_silence_timeout_sec", "Silence auto-end", "Drop-in",
        "End a call automatically after this many seconds with no relayed "
        "audio from either side. Effective only when the relay noise gate is "
        "on, so true silence is detectable.",
        "float", min=0.0, max=600.0, unit="sec", step=5,
    ),
    FieldSpec(
        "dropin_relay_gate_dbfs", "Relay noise gate", "Drop-in",
        "Audio quieter than this (dBFS) isn't relayed to the other room — "
        "silences bounced echo and room tone. Lower = more permissive "
        "(relays quieter audio); higher = stricter.",
        "float", min=-120.0, max=0.0, unit="dBFS", step=1, widget="slider",
        slider_labels=("relays everything", "relays only loud sound"),
    ),
    FieldSpec(
        "calls_away_enabled", "Calls from away", "Drop-in",
        "Household members' phones can call rooms, and be rung by them, "
        "while they're away from home. The ringing goes through the "
        "house's private away chat link; the sound goes directly between "
        "the phone and the house, and needs fast transfer in Friend Houses. "
        "Works best when the router has UPnP on or a port forward. Off = "
        "away phones can't call or be rung, and calls going on now end. "
        "Calls at home are unaffected.",
        "bool", needs_internet=True,
    ),

    # ─── Rooms ─────────────────────────────────────────────────────────
    FieldSpec(
        "room_calibration_auto", "Tune speakers on their own", "Rooms",
        "When a satellite joins or moves into a room with other speakers, "
        "measure its speaker delay on its own (every speaker in the room "
        "plays a short chirp), once the room is idle; in quiet hours it "
        "waits for them to end. Off = only when you press Tune the speakers "
        "in the room.",
        "bool",
    ),

    # ─── News ──────────────────────────────────────────────────────────
    FieldSpec(
        "news_auto_fetch", "Auto-fetch topic news", "News",
        "Automatically fetch news for everyone's topics of interest during "
        "the daily background job. Off = only the general local/national/"
        "global briefing is pre-fetched; topic feeds are pulled only when "
        "someone asks and confirms. Does NOT authorize verbal fetches.",
        "bool", needs_internet=True,
    ),
    FieldSpec(
        "news_items_per_ask", "Stories per ask", "News",
        "How many stories each news ask reads back — per geographic scope "
        "in the general briefing and per topics/subject query. Editable by "
        "voice too ('give me 5 stories').",
        "int", min=1, max=10, unit="items", widget="slider",
        slider_labels=("fewer stories", "more stories"),
    ),
    # "Local news location" (news_location) moved to Settings → Household →
    # Home location in 1.4.1 (domovoi/home_location.py); its search words
    # went with it (the 'home-location' section in web/static/settings.jsx).
    FieldSpec(
        "news_retention_days", "News retention", "News",
        "How long fetched news items are kept before the daily sweep deletes "
        "them. Favorited items are never auto-deleted.",
        "int", min=1, max=3650, unit="days", step=1,
    ),
    FieldSpec(
        "news_fetch_hour", "News fetch hour", "News",
        "Hour of day (0-23) the daily news fetch runs. Early morning keeps "
        "the briefing ready before the first 'what's the news' of the day.",
        "int", min=0, max=23,
    ),

    # ─── Timers & reminders (house-wide delivery, V018) ────────────────
    FieldSpec(
        "timer_offline_grace_sec", "Late-joiner window", "Timers & reminders",
        "A room that connects or reconnects within this long after a timer "
        "or reminder goes off still announces it. After a Domovoi server restart "
        "the window starts once the server accepts rooms again.",
        "float", section="advanced", tier="hot", min=0, max=900, unit="sec",
    ),
    FieldSpec(
        "timer_announce_busy_wait_sec", "Wait for a follow-up", "Timers & reminders",
        "How long an announcement holds back while a room is expecting a "
        "follow-up answer or has just finished speaking. Replies and captures "
        "are always waited out.",
        "float", section="advanced", tier="hot", min=0, max=300, unit="sec",
    ),
    FieldSpec(
        "timer_announce_max_wait_sec", "Longest wait for a busy room", "Timers & reminders",
        "A room still busy (answering, listening, recording) after this long "
        "is interrupted, so a timer or reminder is never skipped. A call "
        "is not ended: the announcement is said over it after 45 seconds.",
        "float", section="advanced", tier="hot", min=30, max=1800, unit="sec",
    ),
    FieldSpec(
        "timer_fire_retention_days", "Keep timer history", "Timers & reminders",
        "How long fired timers and reminders, and where they were heard, are "
        "kept.",
        "int", section="advanced", tier="hot", min=1, max=90, unit="days",
    ),

    # ─── Workers (restart to apply, but the extractor's switch) ────────
    FieldSpec(
        "memory_extractor_enabled", "Memory extractor worker", "Workers",
        "Enable the worker that mines conversations for long-term memories. "
        "Off = no new memories are inferred. Applies immediately.",
        "bool",
    ),
    FieldSpec(
        "news_enabled", "News worker", "Workers",
        "Enable the daily news fetcher (general briefing + feed discovery + "
        "retention sweep). Off = no background news fetching. Takes effect "
        "after a restart.",
        "bool", tier="restart", needs_internet=True,
    ),
    FieldSpec(
        "memory_extractor_loop_sec", "Memory extractor interval", "Workers",
        "How often the memory extractor scans for new facts. Takes effect "
        "after a restart.",
        "float", tier="restart", min=10, max=3600, unit="sec", step=5,
    ),

    # ─── Advanced (folded + warning) ───────────────────────────────────
    # Wake-word training (domovoi/wake_trainer_setup.py,
    # scripts/wake_word/train_wake_word.py). Read at each training, so
    # 'hot'. The command itself is NOT here: whatever it names runs as the
    # service user, so it stays server configuration (see the module
    # docstring); "Turn on wake-word training" writes it.
    FieldSpec(
        "wake_word_trainer_enabled", "Wake-word training", "Wake words",
        "Train the wake words recorded in Settings → Voice → Wake words. Turn it on "
        "with Settings → Voice → Wake words → \"Turn on wake-word training\", which "
        "builds the trainer and downloads its training data first; switched "
        "on here without that, every training fails with \"image not "
        "found\". Off: no new training starts (one already running "
        "finishes). Applies immediately.",
        "bool", section="advanced", tier="reapply", needs_internet=True,
    ),
    # Friend Houses (domovoi/friend_houses/service.py): reapplied at once,
    # which starts or stops the private connection.
    FieldSpec(
        "friend_houses_enabled", "Friend Houses", "Friend Houses",
        "Message and share lists with friends’ houses, house to house, with "
        "no company server in between. Off: "
        "nothing runs and nothing connects. On: this house can be friended "
        "by other Domovoi houses and reached only by them, through the Tor "
        "network (a private connection; no Coders Farm server is involved). "
        "Where using Tor is restricted, leave it off. Applies immediately.",
        "bool", section="advanced", tier="reapply", needs_internet=True,
    ),
    FieldSpec(
        "wake_word_train_timeout_sec", "Training time limit", "Wake words",
        "How long one wake word may train before it is stopped and marked "
        "failed. 0 (the default) sizes it to this server: an hour on a GPU "
        "(a word takes about 20 minutes, 26 the first time), two hours or "
        "more on the CPU (about 75 minutes a word on 8 cores). Raise it "
        "with more samples below.",
        "int", section="advanced", tier="hot", min=0, max=86400, unit="sec", step=300,
    ),
    FieldSpec(
        "wake_trainer_n_samples", "Synthetic clips per wake word", "Wake words",
        "How many synthetic recordings of the phrase training generates. "
        "0 = the trainer's 5000. 20000 or more cuts near-miss false wakes "
        "(\"hey dominic\" for \"hey domovoi\") and adds about 15 minutes on "
        "a GPU, much more on the CPU: raise the time limit with it.",
        "int", section="advanced", tier="hot", min=0, max=100000,
    ),
    FieldSpec(
        "wake_trainer_n_samples_val", "Synthetic validation clips", "Wake words",
        "Synthetic recordings held back to check the model while it "
        "trains. 0 = the trainer's 1000.",
        "int", section="advanced", tier="hot", min=0, max=20000,
    ),
    FieldSpec(
        "wake_trainer_steps", "Training steps", "Wake words",
        "0 = the trainer's 50000. Fewer is faster and usually worse.",
        "int", section="advanced", tier="hot", min=0, max=500000,
    ),
    FieldSpec(
        "wake_trainer_real_target_fraction", "Share of recorded clips", "Wake words",
        "How much of the positive set is copies of the clips recorded on "
        "your rooms (each copy gets different room echo and noise). "
        "0 = the trainer's 0.2. More only helps with many varied "
        "recordings; with few it learns those exact takes.",
        "float", section="advanced", tier="hot", min=0, max=0.9, step=0.05,
    ),
    FieldSpec(
        "wake_trainer_cpus", "CPUs for training", "Wake words",
        "How many CPUs a training may use. 0 = all but a quarter of them, "
        "at least two left for the voice pipeline. Training always gets "
        "the CPU last when voice needs it.",
        "float", section="advanced", tier="hot", min=0, max=256, step=1,
    ),
    FieldSpec(
        "wake_trainer_memory_gb", "Memory for training", "Wake words",
        "The most memory a training may use, in GB. It needed about 9.3 GB "
        "at the defaults; a run that needs more than this stops with an "
        "out-of-memory error instead of slowing the whole server down.",
        "int", section="advanced", tier="hot", min=4, max=256, unit="GB", step=1,
    ),
    FieldSpec(
        "database_url", "Database URL", "Connections",
        "PostgreSQL connection string the Domovoi server uses for ALL state. "
        "A wrong value means it can't reach its database and nothing works. "
        "Takes effect after a restart.",
        "str", section="advanced", tier="restart",
    ),
    FieldSpec(
        "ollama_url", "Ollama URL", "Connections",
        "Where the local Ollama server lives (LLM routing + Q&A). Wrong = "
        "voice commands that need the LLM fail. Takes effect after a restart.",
        "str", section="advanced", tier="restart",
    ),
    FieldSpec(
        "searxng_url", "SearxNG URL", "Connections",
        "Where the SearxNG metasearch instance lives (powers 'check that "
        "online'). Takes effect after a restart.",
        "str", section="advanced", tier="restart", needs_internet=True,
    ),
    FieldSpec(
        "mpd_host", "MPD host", "Connections",
        "Address the Domovoi server uses to reach the per-room MPD music "
        "containers. Almost always 127.0.0.1 — the containers publish "
        "their control port on IPv4 loopback only, so the name "
        "'localhost' is rewritten to 127.0.0.1 rather than resolved. "
        "Takes effect after a restart.",
        "str", section="advanced", tier="restart",
    ),
    FieldSpec(
        "mpd_port_base_control", "MPD control port base", "Connections",
        "Starting port for per-room MPD control sockets (each room gets the "
        "next port up). Changing this after rooms are provisioned can collide "
        "with running containers. Takes effect after a restart.",
        "int", section="advanced", tier="restart", min=1024, max=65000, step=1,
    ),
    FieldSpec(
        "music_dir", "Music directory", "Paths",
        "Folder the library is indexed from and downloads are written to. "
        "It must exist and Domovoi's service user must be able to read it. "
        "Takes effect after a restart (the rooms' music players are made "
        "again on the new folder). On the Windows install the folder is "
        "moved in Settings → Household → Media folders instead.",
        "str", section="advanced", tier="restart", check=_media_dir_problem,
    ),
    FieldSpec(
        "videos_dir", "Videos directory", "Paths",
        "Folder the Videos tab and the Files page's Videos library show. "
        "Created at startup when it is inside the home folder; a folder "
        "anywhere else (an external drive) must already exist. Wrong path = "
        "the Videos library disappears from Files. Takes effect after a "
        "restart (the dashboard reads it when it starts). On the Windows "
        "install the folder is moved in Settings → Household → Media "
        "folders instead.",
        "str", section="advanced", tier="restart", check=_videos_dir_problem,
    ),
    FieldSpec(
        "sounds_dir", "Sounds directory", "Domovoi's own files",
        "Where Domovoi keeps the greeting and notification clips it renders "
        "and serves (its own working files, not a household folder). Takes "
        "effect after a restart.",
        "str", section="advanced", tier="restart",
    ),
    FieldSpec(
        "whisper_model", "Whisper model", "Speech-to-text",
        "faster-whisper model used for transcription (e.g. large-v3, or "
        "small.en on a CPU). A model that can't load at startup drops to the "
        "CPU fallback model below, and the Models page says so. Takes effect "
        "after a restart.",
        "str", section="advanced", tier="restart",
    ),
    FieldSpec(
        "whisper_device", "Whisper device", "Speech-to-text",
        "Where Whisper runs: 'cuda' (NVIDIA GPU) or 'cpu'. cuda on a machine "
        "without one can't load, so startup drops to the CPU fallback model. "
        "Saving a device whose saved compute type can't run there (float16 on "
        "cpu) resets the compute type to 'auto'. Takes effect after a restart.",
        "choice", section="advanced", tier="restart", choices=["cuda", "cpu"],
    ),
    FieldSpec(
        "whisper_compute_type", "Whisper compute type", "Speech-to-text",
        "The number format Whisper runs in. 'auto' (the default) follows the "
        "device: float16 on cuda, int8 on cpu. int8 halves memory at "
        "near-identical accuracy and is the CPU choice; float16, bfloat16 "
        "and int8_float16 are GPU-only, so they are refused together with "
        "the cpu device. Takes effect after a restart.",
        "choice", section="advanced", tier="restart",
        choices=list(WHISPER_COMPUTE_TYPE_CHOICES),
    ),
    FieldSpec(
        "whisper_cpu_fallback_model", "Whisper CPU fallback model", "Speech-to-text",
        "What startup loads instead — on cpu, at int8 — when the configured "
        "Whisper can't load (no NVIDIA GPU, too big to fit, a compute type "
        "the device can't run). small.en suits an English-speaking household; "
        "use small for other languages; blank turns the fallback off. If "
        "this fails too, the Domovoi server starts without speech "
        "recognition. Takes effect after a restart.",
        "str", section="advanced", tier="restart",
    ),
    FieldSpec(
        "whisper_cpu_threads", "Whisper CPU threads", "Speech-to-text",
        "How many CPU threads Whisper transcribes with when it runs on the "
        "CPU (the cpu device, or the CPU fallback model). 0 (the default) "
        "uses one per physical core; a number pins it. More threads means "
        "a shorter wait after every command, up to the core count, but "
        "leaves less CPU for the language model while it works. Ignored on "
        "cuda. Takes effect after a restart.",
        "int", section="advanced", tier="restart", min=0, max=256, step=1,
    ),
    FieldSpec(
        "whisper_short_window_enabled", "Fast decoding for short commands",
        "Speech-to-text",
        "On by default: with an English-only (.en) model, a capture of "
        "up to 9 seconds (every spoken command) is decoded on a 10-second "
        "window instead of the 30 seconds Whisper normally pads everything "
        "to, which cuts the wait for a transcript to about a quarter on a "
        "CPU. Command accuracy was the same on clean recordings; with "
        "simulated room echo and noise the short window changed about 1 "
        "command in 10 (as many better as worse in some rooms, a few more "
        "worse in others), which the second hearing below makes up for. "
        "Longer captures, multilingual models, and any short decode that "
        "comes back blank or unsure still use the 30-second path. Off uses "
        "the 30-second path for everything.",
        "bool", section="advanced", tier="hot",
    ),
    FieldSpec(
        "whisper_short_window_recheck", "Second hearing for unmatched commands",
        "Speech-to-text",
        "On by default: when a short-window transcript matches no quick "
        "command and isn't a question the answering model takes on its own "
        "— so it would go to the slower language-model router — the same "
        "audio is decoded again the 30-second way and that text is used. "
        "It catches commands the short window misheard, for about a "
        "second on those turns; quick commands, general-knowledge "
        "questions (\"What is the capital of France?\") and requests for a "
        "joke or a story keep their speed. "
        "Off routes the short-window text as it is.",
        "bool", section="advanced", tier="hot",
    ),
    FieldSpec(
        "stt_denoise", "Clean up noise before transcribing (experiment)",
        "Speech-to-text",
        "Off by default. An experiment for noisy rooms: 'spectral' cleans "
        "up a spoken command's audio with a built-in filter before Whisper "
        "hears it. Wake words and voice recognition always hear the room "
        "as it is, and any error uses the raw audio. In a test with "
        "synthetic party noise it neither helped nor hurt, so leave it off "
        "unless you are comparing. Applies on the next command.",
        "choice", section="advanced", tier="hot",
        choices=list(STT_DENOISE_MODES), choice_labels=dict(STT_DENOISE_LABELS),
    ),
    FieldSpec(
        "speculative_stt_enabled", "Start transcribing at the first pause",
        "Speech-to-text",
        "On by default: while a room is still waiting out its "
        "end-of-speech silence, Whisper starts on what it has at the first "
        "short pause, and that transcript is used when nothing was said "
        "after it — so the silence and the transcription overlap instead "
        "of adding up. Each pause somebody talks past costs one extra "
        "transcription of CPU. Off transcribes only after the room "
        "stops listening.",
        "bool", section="advanced", tier="hot",
    ),
    FieldSpec(
        "early_commit_enabled", "Stop listening early on a whole command",
        "Speech-to-text",
        "When the transcript taken at a pause is a whole closed command "
        "(\"pause the music\", \"what's playing\"), stop listening after a "
        "short hold instead of the room's full end-of-speech silence, "
        "and answer. Anything said after the hold is lost. Only rooms "
        "running this release's code are ended early; each can opt out in "
        "its own Listening settings. Needs \"Start transcribing at the "
        "first pause\" on.",
        "bool", section="advanced", tier="hot",
    ),
    FieldSpec(
        "early_commit_tier_b", "Stop early on timers, numbers and the clock too",
        "Speech-to-text",
        "Also stop early on phrases a pause can split, with the longer hold: "
        "a timer or reminder duration (\"… for the pasta\" after the hold is "
        "lost), \"volume 40\", clock questions (\"what time is it … in "
        "Tokyo\"), and every one-word command (\"stop\" is also the start of "
        "\"stop the timer\"). Off keeps early stops to the closed phrases.",
        "bool", section="advanced", tier="hot",
    ),
    FieldSpec(
        "early_commit_hold_a_ms", "Early-stop hold (closed phrases)",
        "Speech-to-text",
        "How much silence after the last word before a closed phrase "
        "(\"pause the music\") ends the capture. Longer is safer and slower.",
        "int", section="advanced", tier="hot", min=200, max=2000, unit="ms", step=50,
    ),
    FieldSpec(
        "early_commit_hold_b_ms", "Early-stop hold (timers, numbers, clock)",
        "Speech-to-text",
        "How much silence after the last word before a phrase a pause can "
        "split (\"set a timer for ten minutes\") ends the capture. Keep it "
        "above the closed-phrase hold.",
        "int", section="advanced", tier="hot", min=200, max=3000, unit="ms", step=50,
    ),
    FieldSpec(
        "fastlane_mode", "Fast lane", "Speech-to-text",
        "A small streaming recognizer that follows each command while it is "
        "being spoken and notices a finished simple one (pause, volume up, a "
        "timer) before the room stops listening. 'shadow' only LOGS what "
        "it would have done and whether Whisper agreed (GET /v1/stats/latency "
        "counts them); every reply is exactly what it would have been. 'off' "
        "(the default) loads nothing. Needs the fastlane extra; the model "
        "(a 103 MB download) arrives on first enable. Applies immediately.",
        "choice", section="advanced", tier="reapply", choices=["off", "shadow"],
    ),
    FieldSpec(
        "fastlane_model", "Fast lane model", "Speech-to-text",
        "Which pinned streaming model the fast lane runs; each one is "
        "downloaded from a fixed address and checked against a fixed "
        "SHA-256. Takes effect after a restart.",
        "choice", section="advanced", tier="restart",
        choices=["nemo-fastconformer-en-80ms-int8"],
    ),
    FieldSpec(
        "fastlane_cpu_threads", "Fast lane CPU threads", "Speech-to-text",
        "CPU threads for the fast lane's single worker, shared by every room. "
        "1 keeps up with several rooms talking at once on a modern CPU. "
        "Takes effect after a restart.",
        "int", section="advanced", tier="restart", min=1, max=16,
    ),
    FieldSpec(
        "ws_ping_interval_sec", "WS ping interval", "Networking",
        "How often the Domovoi server pings each room device's WebSocket to "
        "detect a dead connection. Lower = faster dead-socket detection, "
        "slightly more traffic. Takes effect after a restart.",
        "float", section="advanced", tier="restart", min=1, max=120, unit="sec", step=1,
    ),

    # ─── Security ──────────────────────────────────────────────────────
    FieldSpec(
        "satellite_pairing_strict", "Strict room pairing", "Security",
        "Require every room device to be let in deliberately. ON (the default "
        "for a new install) = a tokenless connection is refused, and a "
        "room's first pairing waits under 'waiting for approval' until you "
        "type in the six-digit code the room device is showing and saying — "
        "so a new or re-flashed Pi needs you at the dashboard. OFF = "
        "trust-on-first-use: a room that has never paired still accepts a "
        "tokenless connection, while any room that HAS paired is fully "
        "protected. Takes effect after a restart.",
        "bool", section="advanced", tier="restart",
    ),
    FieldSpec(
        "satellite_hello_timeout_sec", "Room device hello deadline", "Security",
        "How long a newly connected room device gets to send its hello "
        "frame before the server drops it. Nothing is provisioned or listed "
        "for a room until its hello has passed the pairing check, so a bare "
        "connection from any device on the LAN never creates a room. Real "
        "room devices say hello immediately; raise this only on a very slow "
        "link. Takes effect after a restart.",
        "float", section="advanced", tier="restart", min=1, max=60, unit="sec", step=1,
    ),
    # 'hot' holds for the web process too: it reads the live value from the
    # core's /v1/admin/snapshot, like home_problems_visibility above.
    FieldSpec(
        "guest_queue_editing", "Guests can change the music in a playing room", "Security",
        "Let a phone or browser that hasn't been paired (a guest on your "
        "Wi-Fi) see the queue of a room that is playing, add songs to it, "
        "remove and reorder them, and pause, resume, skip or go back. A "
        "guest can't clear a queue or stop a room, can't remove the song "
        "that's playing, and can't see or change a room that isn't playing. "
        "Device blocks still apply, a guest's changes are rate-limited, and "
        "you can ban a guest in Settings → Phones & browsers. Off = only paired "
        "devices and the admin can see or change a room's queue or its "
        "playback. Applies immediately.",
        "bool", tier="hot",
    ),
    # 'hot' holds for the web process too, like guest_queue_editing above:
    # the web reads the live value from the core's snapshot.
    FieldSpec(
        "admin_reload_window_min", "Stay signed in after a reload", "Security",
        "How long after your last change as admin a reload of the "
        "dashboard, or a new tab in the same browser, keeps you signed in "
        "with no password prompt. Admin always signs out after 1 hour idle "
        "(an hour with no admin change), so this can't be longer than an "
        "hour. Only the browser you signed in with gets it back, and "
        "signing out ends it at once. After it, a reload can still look at "
        "everything but asks for the password before changing anything. "
        "0 = every reload asks again. Applies immediately.",
        "int", tier="hot", min=0, max=ADMIN_RELOAD_WINDOW_MAX_MIN, unit="min", step=15,
        widget="slider",
        slider_labels=("asks on every reload", "stays signed in longer"),
    ),
    FieldSpec(
        "satellite_adoption_enabled", "USB room adoption", "Security",
        "Scan the Domovoi server's USB ports for unprovisioned room devices "
        "(the plug-in-and-adopt flow in Settings → Rooms). Turn off to "
        "stop scanning removable drives entirely.",
        "bool", tier="hot",
    ),
    FieldSpec(
        "satellite_adoption_advertise_url", "Adoption server URL", "Security",
        "The core WebSocket URL written into adopted room devices' config "
        "(e.g. ws://192.168.1.50:6370). 'auto' (or empty) detects the LAN "
        "address at adopt time — set a URL only when the server has several "
        "network interfaces and autodetection picks the wrong one.",
        "str", section="advanced", tier="hot",
    ),
    FieldSpec(
        "usb_stick_wifi", "USB sticks may use Wi-Fi (not tested yet)", "Security",
        "Old computers (Settings → Rooms → add a spare device → USB "
        "stick): let a stick made from now on set the computer up over "
        "Wi-Fi, with Debian's own network and password questions. OFF (the "
        "default) = the stick needs a network cable and says so before "
        "anything is erased. Not yet tested on real laptops. Applies to the "
        "next stick you prepare.",
        "bool", section="advanced", tier="hot",
    ),
]


FIELD_BY_NAME: dict[str, FieldSpec] = {f.name: f for f in EDITABLE_FIELDS}


def editable_field_names() -> set[str]:
    return set(FIELD_BY_NAME)


def auto_step(lo: float, hi: float, *, integer: bool) -> float | int:
    """About a twentieth of the range, rounded to 1, 2 or 5 × 10^n (the
    nearest of the three in ratio, so never more than ~1.4× a twentieth:
    at most a fourteenth of the range). Whole numbers never step by less
    than 1."""
    span = float(hi) - float(lo)
    if span <= 0:
        return 1
    raw = span / 20.0
    exp = math.floor(math.log10(raw))
    mant = raw / 10.0 ** exp
    best = min((1, 2, 5, 10), key=lambda m: abs(math.log10(mant / m)))
    if best == 10:
        best, exp = 1, exp + 1
    # Through a decimal string, so 0.05 is 0.05 and not 0.05000000000000001.
    step = float(f"{best}e{exp}")
    if integer:
        return max(1, int(round(step)))
    return step


def effective_step(spec: FieldSpec) -> float | int | None:
    """How far one arrow press moves an int/float field: its own ``step``
    when it sets one, else :func:`auto_step` over min..max (1 for a whole
    number with no range). None for every other type, and for a float
    with no range (there is none today; a test holds that).

    The ONE place a step is decided: the server sends it with every field
    (``/v1/admin/config``, ``/v1/admin/satellite/{room}/config``) and the
    dashboard, Android and iOS read it from there."""
    if spec.type not in ("int", "float"):
        return None
    integer = spec.type == "int"
    if spec.step is not None:
        return max(1, int(spec.step)) if integer else spec.step
    if spec.min is None or spec.max is None:
        return 1 if integer else None
    return auto_step(spec.min, spec.max, integer=integer)


def widget_payload(spec: FieldSpec) -> dict[str, object]:
    """The keys every config read adds for a field's control: ``step``,
    and ``widget`` / ``slider_labels`` (a slider only when the field has
    both ends and words for them; otherwise a number box)."""
    slider = (
        spec.widget == "slider"
        and spec.type in ("int", "float")
        and spec.min is not None and spec.max is not None
        and spec.slider_labels is not None
    )
    return {
        "step": effective_step(spec),
        "keywords": list(spec.keywords),
        "widget": "slider" if slider else None,
        "slider_labels": list(spec.slider_labels) if slider and spec.slider_labels else None,
    }


#: The longest text a setting takes, core or plugin: room for any path or
#: address, and nothing that bloats domovoi/.env.
MAX_SETTING_CHARS = 4096
TOO_LONG = f"is too long ({MAX_SETTING_CHARS} characters at most)"


def coerce_and_validate(spec: FieldSpec, value: object) -> object:
    """Coerce a raw (JSON) value to the field's type and validate it
    against the spec's bounds/choices. Returns the coerced value, or
    raises ``ValueError`` with a user-facing message.

    pydantic's ``Settings`` does NOT validate on attribute assignment, so
    this is the only gate before the value is written onto the live
    singleton — it must reject a bad type/range rather than let it stick.
    """
    t = spec.type
    if t == "bool":
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)) and math.isfinite(value):
            return bool(value)
        if isinstance(value, str):
            v = value.strip().lower()
            if v in ("true", "1", "yes", "on"):
                return True
            if v in ("false", "0", "no", "off"):
                return False
        raise ValueError("expected true or false")

    if t == "int":
        try:
            fv = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError, OverflowError):
            raise ValueError("expected a whole number")
        if not math.isfinite(fv) or fv != int(fv):
            raise ValueError("expected a whole number")
        coerced: object = int(fv)
    elif t == "float":
        try:
            coerced = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError, OverflowError):
            raise ValueError("expected a number")
        # NaN passes every range comparison below.
        if not math.isfinite(coerced):
            raise ValueError("expected a number")
    elif t in ("str", "choice"):
        coerced = str(value)
        if spec.write_only:
            # A pasted key arrives with a stray space or newline more
            # often than not, and nobody can see it to fix it afterwards.
            coerced = coerced.strip()
        if len(coerced) > MAX_SETTING_CHARS:
            raise ValueError(TOO_LONG)
        # A newline would end the .env line early: the text after it reads
        # as a setting of its own to every line-based reader (review of
        # 2026-10-13). No setting needs a control character.
        from domovoi.config_env_writer import control_character

        bad = control_character(coerced)
        if bad is not None:
            raise ValueError(f"can't hold a control character ({bad})")
    else:  # pragma: no cover — guarded by the registry's Literal type
        raise ValueError(f"unknown field type {t!r}")

    if t == "choice" and spec.choices and coerced not in spec.choices:
        raise ValueError(f"must be one of: {', '.join(spec.choices)}")
    if t == "str" and spec.pattern and not re.fullmatch(spec.pattern, coerced):  # type: ignore[arg-type]
        raise ValueError(spec.pattern_help or "does not match the expected format")
    if t == "str" and spec.check is not None and coerced:
        problem = spec.check(coerced)  # type: ignore[arg-type]
        if problem:
            raise ValueError(problem)
    if spec.min is not None and coerced < spec.min:  # type: ignore[operator]
        raise ValueError(f"must be at least {spec.min}")
    if spec.max is not None and coerced > spec.max:  # type: ignore[operator]
        raise ValueError(f"must be at most {spec.max}")
    return coerced
