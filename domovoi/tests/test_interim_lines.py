"""The line a voice turn says while it is still working (domovoi/interim.py).

The room said "Just a moment, I'm waking up my language model." on Q&A
turns whose model was not cold at all, just slow to answer (owner report,
2026-11-29). Pinned here, DB-free:

* the words are truthful and plain: "Just a moment, I'm getting ready."
  only for a model /api/ps did not list, "One moment." for a loaded one
  and for one that couldn't be checked; no interim line names machinery;
* nothing is said before the turn has waited INTERIM_AFTER_SEC (3 s), and
  nothing once the answer's first word has come;
* at most one line per turn, whoever says it;
* house commands on a fast path (timers, music, announcements) and typed
  chat never get it;
* ``sdk.speech.interim`` and the music search's "Still looking…" go
  through the same function, so they share the wait and the one slot;
* what the room said first is listed in its history before the reply.
"""

from __future__ import annotations

import asyncio
import time

import pytest

import domovoi.router as router_mod
from domovoi import interim, streaming
from domovoi.clients.ollama import QAWithUncertainty
from domovoi.config import settings
from domovoi.models import Context, Intent, Response
from domovoi.router import _ready_for, heard_text, route
from domovoi.sdk.speech import SpeechAPI
from domovoi.spoken_answer import SpokenAnswer, StreamedQA

QUESTION = "what is the capital of mongolia"     # asks the tool model, then Q&A


@pytest.fixture(autouse=True)
def _line_on(monkeypatch):
    monkeypatch.setattr(settings, "ollama_cold_start_notice", True)


@pytest.fixture
def quick(monkeypatch):
    """A 0.1 s wait instead of 3 s, so "slow" is 0.4 s here."""
    monkeypatch.setattr(interim, "INTERIM_AFTER_SEC", 0.1)


class _Client:
    """Ollama as the router sees it: ``cold`` is what /api/ps says (a list
    of unloaded models, [] all loaded, None can't ask); the calls take
    ``route_s`` / ``qa_s`` seconds."""

    def __init__(self, cold, *, route_s: float = 0.0, qa_s: float = 0.0) -> None:
        self.cold = cold
        self.route_s, self.qa_s = route_s, qa_s
        self.twin_used = False

    async def cold_models(self, *roles):
        return self.cold

    async def missing_models(self, *roles):
        return []

    def for_cold_start(self):
        self.twin_used = True
        return self

    async def route(self, transcript, tool_schemas):
        await asyncio.sleep(self.route_s)
        return None

    async def qa_with_uncertainty(self, transcript, history=None, profile_prefix=None):
        await asyncio.sleep(self.qa_s)
        return QAWithUncertainty(answer="Ulaanbaatar.", needs_verification=False)


def _speaker():
    spoken: list[str] = []

    async def speak(text, **kw):
        spoken.append(text)
        return True

    return spoken, speak


@pytest.fixture
def fake_repos(monkeypatch):
    from domovoi.tests.test_router import _FakeSessionRepo, _RecordingLogRepo

    rows: list[dict] = []

    class _Repo(_RecordingLogRepo):
        pass

    _Repo.rows = rows
    monkeypatch.setattr(router_mod, "SessionRepository", _FakeSessionRepo)
    monkeypatch.setattr(router_mod, "IntentLogRepository", _Repo)
    monkeypatch.setattr(router_mod, "ConversationLogRepository", _Repo)
    return rows


async def _ask(monkeypatch, client, text: str = QUESTION, **ctx_kw):
    monkeypatch.setattr(router_mod, "get_ollama_client", lambda: client)
    spoken, speak = _speaker()
    ctx = Context(room_id="office", online=True, speak_interim=speak, **ctx_kw)
    response = await route(Intent(transcript=text, room_id="office"), ctx, None)
    return response, spoken, ctx


# ─── the words ────────────────────────────────────────────────────────────


def test_cold_warm_and_unknown_pick_their_line() -> None:
    assert interim.line_for(interim.COLD) == "Just a moment, I'm getting ready."
    assert interim.line_for(interim.WARM) == "One moment."
    assert interim.line_for(interim.UNKNOWN) == "One moment."
    assert interim.line_for(None) == "One moment."


def test_no_interim_line_names_machinery() -> None:
    from domovoi.handlers.music import STILL_LOOKING_TEXT

    for line in (interim.COLD_TEXT, interim.SLOW_TEXT, STILL_LOOKING_TEXT):
        low = line.lower()
        for word in ("language model", "model", "llm", "ollama", "waking", "loading", " ai"):
            assert word not in low, (word, line)
        assert len(line) <= interim.INTERIM_MAX_CHARS


def test_the_wait_is_about_three_seconds() -> None:
    assert interim.INTERIM_AFTER_SEC == 3.0


# ─── the router: truthful, late, once ─────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("cold, line, twin", [
    (["llama3.2:3b"], interim.COLD_TEXT, True),
    ([], interim.SLOW_TEXT, False),
    (None, interim.SLOW_TEXT, False),
], ids=["cold", "warm", "unknown"])
async def test_a_slow_answer_hears_the_line_for_its_model(
    monkeypatch, fake_repos, quick, cold, line, twin,
) -> None:
    client = _Client(cold, qa_s=0.4)
    response, spoken, ctx = await _ask(monkeypatch, client)
    assert response.text == "Ulaanbaatar."
    assert spoken == [line]
    assert ctx.interim_said == [line]
    assert client.twin_used is twin


@pytest.mark.asyncio
@pytest.mark.parametrize("cold", [["llama3.2:3b"], [], None], ids=["cold", "warm", "unknown"])
async def test_nothing_before_the_wait(monkeypatch, fake_repos, quick, cold) -> None:
    """A model /api/ps did not list that answers quickly anyway (the old
    false "waking up") hears nothing first."""
    response, spoken, _ = await _ask(monkeypatch, _Client(cold, route_s=0.02, qa_s=0.02))
    assert response.text == "Ulaanbaatar." and spoken == []


@pytest.mark.asyncio
async def test_a_slow_router_and_a_slow_answer_say_one_line(monkeypatch, fake_repos, quick) -> None:
    response, spoken, ctx = await _ask(monkeypatch, _Client([], route_s=0.4, qa_s=0.4))
    assert response.text == "Ulaanbaatar."
    assert spoken == [interim.SLOW_TEXT] and ctx.interim_said == [interim.SLOW_TEXT]


@pytest.mark.asyncio
async def test_the_wait_counts_from_the_start_of_the_turn(monkeypatch, fake_repos) -> None:
    """The real 3 s: a turn already 2.9 s old says it 0.1 s into the call;
    one that has just begun says nothing for a 0.3 s answer."""
    _, spoken, _ = await _ask(monkeypatch, _Client([], qa_s=0.5), turn_started=time.monotonic() - 2.9)
    assert spoken == [interim.SLOW_TEXT]
    _, spoken, _ = await _ask(monkeypatch, _Client([], qa_s=0.3), turn_started=time.monotonic())
    assert spoken == []


@pytest.mark.asyncio
async def test_the_setting_turns_the_line_off(monkeypatch, fake_repos, quick) -> None:
    monkeypatch.setattr(settings, "ollama_cold_start_notice", False)
    _, spoken, _ = await _ask(monkeypatch, _Client(["llama3.2:3b"], qa_s=0.4))
    assert spoken == []


@pytest.mark.asyncio
async def test_ready_for_never_speaks() -> None:
    spoken, speak = _speaker()
    ctx = Context(room_id="office", speak_interim=speak)
    for cold, warmth in ((["x"], interim.COLD), ([], interim.WARM), (None, interim.UNKNOWN)):
        client = _Client(cold)
        assert (await _ready_for(client, ctx, "qa"))[1] == warmth
    assert spoken == []


# ─── fast paths and typed chat ────────────────────────────────────────────


@pytest.mark.parametrize("said", [
    "set a timer for 5 minutes",
    "play some jazz",
    "pause the music",
    "announce dinner is ready",
    "what time is it",
])
def test_house_commands_never_wait_on_a_model(said) -> None:
    """Fast paths: no tool model and no Q&A model is asked, so no line can
    come up (the line is only said around a model call)."""
    from domovoi.router import goes_to_the_tool_model, plan_route

    assert plan_route(said) is not None, said
    assert goes_to_the_tool_model(said) is False, said


@pytest.mark.asyncio
async def test_a_fast_path_turn_says_nothing_even_when_late(monkeypatch, fake_repos) -> None:
    """A turn already 10 s old with the wait at zero, and a model that would
    fail the test if asked: the clock's fast path answers, and nothing is
    said first."""
    monkeypatch.setattr(interim, "INTERIM_AFTER_SEC", 0.0)

    class _NoModel:
        def __getattr__(self, name):
            raise AssertionError(f"a fast path asked the model ({name})")

    response, spoken, ctx = await _ask(
        monkeypatch, _NoModel(), "what time is it", turn_started=time.monotonic() - 10,
    )
    assert response.text and spoken == [] and ctx.interim_said == []


@pytest.mark.asyncio
async def test_typed_and_away_chat_say_and_show_nothing(monkeypatch, fake_repos, quick) -> None:
    """A phone or web text turn has no room speaker (phone_voice builds its
    Context without speak_interim): the slow answer just comes, and its
    text carries no interim line."""
    monkeypatch.setattr(router_mod, "get_ollama_client", lambda: _Client(["llama3.2:3b"], qa_s=0.3))
    ctx = Context(room_id="office", online=True, device_kind="phone")
    response = await route(Intent(transcript=QUESTION, room_id="office"), ctx, None)
    assert response.text == "Ulaanbaatar."
    assert ctx.interim_said == [] and heard_text(ctx, response.text) == "Ulaanbaatar."
    assert await interim.say(ctx, interim.SLOW_TEXT) is False
    assert await interim.while_waiting(ctx, asyncio.sleep(0.2, "done"), "One moment.") == "done"
    assert ctx.interim_said == []


# ─── the one function: once per turn, never early ─────────────────────────


@pytest.mark.asyncio
async def test_say_refuses_a_line_in_the_first_seconds() -> None:
    spoken, speak = _speaker()
    young = Context(room_id="office", speak_interim=speak, turn_started=time.monotonic())
    assert await interim.say(young, "One moment.") is False
    old = Context(room_id="office", speak_interim=speak, turn_started=time.monotonic() - 3.5)
    assert await interim.say(old, "One moment.") is True
    assert spoken == ["One moment."] and old.interim_said == ["One moment."]


@pytest.mark.asyncio
async def test_at_most_once_per_turn() -> None:
    spoken, speak = _speaker()
    ctx = Context(room_id="office", speak_interim=speak)
    assert await interim.say(ctx, "One moment.") is True
    assert await interim.say(ctx, "Still looking…") is False
    assert await interim.while_waiting(ctx, asyncio.sleep(0.05, 1), "One moment.") == 1
    assert spoken == ["One moment."]


@pytest.mark.asyncio
async def test_while_waiting_is_quiet_once_the_answer_has_started(quick) -> None:
    spoken, speak = _speaker()
    ctx = Context(room_id="office", speak_interim=speak)
    assert await interim.while_waiting(
        ctx, asyncio.sleep(0.3, "ok"), "One moment.", started=lambda: True,
    ) == "ok"
    assert spoken == []
    assert await interim.while_waiting(ctx, asyncio.sleep(0.3, "ok"), lambda: "One moment.") == "ok"
    assert spoken == ["One moment."]


@pytest.mark.asyncio
async def test_while_waiting_passes_errors_and_cancels_its_work() -> None:
    async def boom():
        raise RuntimeError("model down")

    ctx = Context(room_id="office")
    with pytest.raises(RuntimeError):
        await interim.while_waiting(ctx, boom(), "One moment.")

    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def slow():
        started.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    _, speak = _speaker()
    outer = asyncio.create_task(interim.while_waiting(Context(speak_interim=speak), slow(), "x"))
    await started.wait()
    outer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await outer
    assert cancelled.is_set()


# ─── the SDK and the music search share it ────────────────────────────────


@pytest.mark.asyncio
async def test_the_sdk_line_follows_the_same_rules() -> None:
    spoken, speak = _speaker()
    api = SpeechAPI("finder")
    young = Context(room_id="office", speak_interim=speak, turn_started=time.monotonic())
    assert await api.interim(young, "Still looking…") is False          # too early
    ctx = Context(room_id="office", speak_interim=speak, turn_started=time.monotonic() - 4)
    assert await interim.say(ctx, interim.SLOW_TEXT) is True             # the core's line
    assert await api.interim(ctx, "Still looking…") is False             # slot taken
    assert spoken == [interim.SLOW_TEXT]


@pytest.mark.asyncio
async def test_the_sdk_goes_through_the_one_function(monkeypatch) -> None:
    calls: list[tuple] = []

    async def fake_say(ctx, text, *, handler=None):
        calls.append((text, handler))
        return True

    monkeypatch.setattr(interim, "say", fake_say)
    _, speak = _speaker()
    assert await SpeechAPI("finder").interim(Context(speak_interim=speak), "Still looking…") is True
    assert calls == [("Still looking…", "finder")]


@pytest.mark.asyncio
async def test_the_music_search_uses_the_shared_wait(monkeypatch) -> None:
    from domovoi.handlers import music

    calls: list[tuple] = []

    async def fake_while(ctx, work, text, *, handler=None, started=None):
        calls.append((text, handler))
        return await work

    monkeypatch.setattr(interim, "while_waiting", fake_while)
    assert await music._still_looking_after(Context(), "music", asyncio.sleep(0, "played")) == "played"
    assert calls == [(music.STILL_LOOKING_TEXT, "music")]


# ─── the streamed answer: the line before the first word ──────────────────


def _streamed_turn(monkeypatch, deltas, wait_line: str):
    """A voice turn whose route() hands back a streamed answer; ``deltas``
    are text pieces, or a float to sleep that long."""
    from domovoi.tests.test_spoken_answer import _no_db, _wav

    seen: dict = {"synth": []}

    async def stream():
        for d in deltas:
            if isinstance(d, float):
                await asyncio.sleep(d)
            else:
                await asyncio.sleep(0)
                yield d

    class _Whisper:
        async def transcribe(self, pcm):
            return "what is the capital of mongolia"

    class _TTS:
        async def synthesize(self, text, engine=None, voice=None):
            seen["synth"].append(text)
            return _wav(0.1)

    async def _route(intent, ctx, session):
        assert ctx.turn_started is not None
        spoken = SpokenAnswer(stream, transcript=intent.transcript)

        async def finish(s):
            return Response(text=spoken.answer, matched_path="qa", online=True), ""

        return Response(text="", matched_path="qa", online=True,
                        qa_stream=StreamedQA(answer=spoken, finish=finish, wait_line=wait_line))

    async def _identify(pcm, embedding=None, **_kw):
        return None

    monkeypatch.setattr(streaming, "get_whisper_client", lambda: _Whisper())
    monkeypatch.setattr(streaming, "get_tts_client", lambda: _TTS())
    monkeypatch.setattr(streaming, "route", _route)
    monkeypatch.setattr(streaming, "session_scope", _no_db)
    monkeypatch.setattr("domovoi.voice_identifier.identify", _identify)
    return seen


async def _run_turn(monkeypatch, deltas, wait_line):
    from domovoi.tests.test_spoken_answer import _FakeWS

    seen = _streamed_turn(monkeypatch, deltas, wait_line)
    ws = _FakeWS()
    sess = streaming.StreamSession(ws, "office")  # type: ignore[arg-type]
    await sess._process_utterance(b"\x00" * 32_000, trigger="wake_word")
    starts = [f for kind, f in ws.frames if kind == "text" and f["type"] == "response_start"]
    return seen, starts, sess


ANSWER = ["Ulaanbaatar is", " the capital of Mongolia.", " It is cold."]


@pytest.mark.asyncio
async def test_a_streamed_answer_slow_to_start_hears_the_line_first(monkeypatch, quick) -> None:
    seen, starts, sess = await _run_turn(monkeypatch, [0.4, *ANSWER], interim.SLOW_TEXT)
    assert [s["text"] for s in starts] == [interim.SLOW_TEXT]          # one response
    assert starts[0]["matched_handler"] == "interim"
    assert seen["synth"] == [interim.SLOW_TEXT, "Ulaanbaatar is the capital of Mongolia.", "It is cold."]
    assert sess._last_spoken_text.startswith(interim.SLOW_TEXT)


@pytest.mark.asyncio
async def test_a_streamed_answer_that_starts_in_time_hears_nothing_first(monkeypatch, quick) -> None:
    seen, starts, _ = await _run_turn(monkeypatch, ANSWER, interim.COLD_TEXT)
    assert [s["text"] for s in starts] == ["Ulaanbaatar is the capital of Mongolia."]
    assert interim.COLD_TEXT not in seen["synth"]


@pytest.mark.asyncio
async def test_a_first_word_in_time_means_no_line_even_if_the_sentence_is_slow(monkeypatch, quick) -> None:
    seen, starts, _ = await _run_turn(monkeypatch, ["Ulaanbaatar", 0.4, " is the capital of Mongolia."],
                                      interim.SLOW_TEXT)
    assert interim.SLOW_TEXT not in seen["synth"]
    assert [s["text"] for s in starts] == ["Ulaanbaatar is the capital of Mongolia."]


# ─── the room's history ───────────────────────────────────────────────────


def test_heard_text_lists_the_line_before_the_reply() -> None:
    ctx = Context(room_id="office")
    assert heard_text(ctx, "Ulaanbaatar.") == "Ulaanbaatar."
    ctx.interim_said.append(interim.SLOW_TEXT)
    assert heard_text(ctx, "Ulaanbaatar.") == f"{interim.SLOW_TEXT} Ulaanbaatar."
    # A shallow copy (the router's) shares what was said.
    assert ctx.model_copy(update={"room_id": "x"}).interim_said is ctx.interim_said


@pytest.mark.asyncio
async def test_the_history_row_carries_the_line_and_the_model_history_does_not(
    monkeypatch, fake_repos, quick,
) -> None:
    from domovoi.tests.test_router import _FakeSessionRepo

    exchanges: list[tuple] = []

    class _Sessions(_FakeSessionRepo):
        async def record_exchange(self, session_id, user, assistant, cap):
            exchanges.append((user, assistant))

    monkeypatch.setattr(router_mod, "SessionRepository", _Sessions)
    response, _, _ = await _ask(monkeypatch, _Client(["llama3.2:3b"], qa_s=0.4))
    assert response.text == "Ulaanbaatar."
    turn = [r for r in fake_repos if "assistant_text" in r][-1]
    assert turn["assistant_text"] == f"{interim.COLD_TEXT} Ulaanbaatar."
    assert exchanges and exchanges[-1][1] == "Ulaanbaatar."
