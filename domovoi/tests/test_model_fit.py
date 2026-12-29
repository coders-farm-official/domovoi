"""The two voice models pushing each other off the graphics card
(domovoi/model_fit.py): noticed from what /api/ps lists, fixed where that is
safe (one answer at a time), otherwise said in the house check, and "getting
ready" not repeated in the room. A fake Ollama that holds one model at a
time stands in for a card that is too small; nothing real is asked."""

from __future__ import annotations

import asyncio

import pytest

from domovoi import house_check, interim, model_fit, model_slots
from domovoi.clients import ollama as ollama_mod
from domovoi.config import settings
from domovoi.models import Context, Intent
from domovoi.tests.test_llm_cold_start import _client
from domovoi.tests.test_model_slots import GIB, _m, _settle, helper  # noqa: F401 - fixture

ROUTER = "qwen3:8b-q4_K_M"
QA = "llama3.2:3b-instruct-q4_K_M"
MIB = 1024 * 1024
ON_CARD = {ROUTER: 7500, QA: 4050}


@pytest.fixture(autouse=True)
def _fresh_queue():
    model_slots._reset_for_tests()
    yield
    model_slots._reset_for_tests()


class OneModelOllama:
    """Holds one model: every call loads its own and drops the other."""

    def __init__(self, holds: int = 1) -> None:
        self.holds = holds
        self.loaded: list[str] = []
        self.on_card = True

    def use(self, model: str) -> None:
        if model in self.loaded:
            self.loaded.remove(model)
        self.loaded.append(model)
        del self.loaded[: -self.holds]

    def rows(self) -> list[dict]:
        return [{"name": m, "model": m, "size": ON_CARD[m] * MIB,
                 "size_vram": ON_CARD[m] * MIB if self.on_card else 0} for m in self.loaded]

    async def chat(self, **kwargs):
        self.use(kwargs["model"])
        await asyncio.sleep(0.01)
        return {"message": {"content": "" if kwargs.get("tools") else "Ulaanbaatar."}}


@pytest.fixture
def house(monkeypatch):
    monkeypatch.setattr(settings, "ollama_tool_model", ROUTER)
    monkeypatch.setattr(settings, "ollama_model", QA)
    monkeypatch.setattr(settings, "memory_use", "smart")

    async def card():
        return 12282

    monkeypatch.setattr(model_fit, "gpu_total_mib", card)
    return OneModelOllama()


def _turn(fake: OneModelOllama) -> None:
    """What one spoken question does: the router, then the answer."""
    for model in (ROUTER, QA):
        model_fit.observe(fake.rows())
        fake.use(model)
        model_fit.note_used(model)


def test_it_takes_a_few_swaps_to_say_so(house, caplog) -> None:
    caplog.set_level("INFO", logger="domovoi.model_fit")
    _turn(house)
    assert not model_fit.thrashing()
    _turn(house)
    _turn(house)
    assert model_fit.thrashing()
    assert sum("isn't holding both" in r.message for r in caplog.records) == 1


def test_a_card_that_holds_both_is_never_judged(house) -> None:
    house.holds = 2
    for _ in range(5):
        _turn(house)
    assert not model_fit.thrashing()


def test_a_processor_only_host_is_never_judged(house) -> None:
    house.on_card = False
    for _ in range(5):
        _turn(house)
    assert not model_fit.thrashing()


def test_a_keep_alive_running_out_is_not_a_swap(house, monkeypatch) -> None:
    clock = [1000.0]
    monkeypatch.setattr(model_fit.time, "monotonic", lambda: clock[0])
    for _ in range(5):
        _turn(house)
        clock[0] += 600
    assert not model_fit.thrashing()


def test_another_model_or_training_is_not_judged(house) -> None:
    from domovoi import smart_memory

    with smart_memory.borrowing():
        for _ in range(5):
            _turn(house)
    assert not model_fit.thrashing()
    model_fit.reset()
    for _ in range(5):
        model_fit.observe(house.rows() + [{"name": "qwen3-vl:2b", "size_vram": MIB}])
        house.use(ROUTER)
        model_fit.note_used(ROUTER)
    assert not model_fit.thrashing()


@pytest.mark.parametrize("total, said", [(12282, True), (8192, True), (None, True), (24576, False)])
async def test_a_card_with_plain_room_for_both_is_left_alone(house, monkeypatch, total, said) -> None:
    """Swapping on a big card means something else (an Ollama told to hold
    one model): the card is not blamed."""

    async def card():
        return total

    monkeypatch.setattr(model_fit, "gpu_total_mib", card)
    for _ in range(3):
        _turn(house)
    assert await model_fit.confirmed() is said


async def test_answers_at_once_is_only_offered_when_it_is_higher(house, monkeypatch) -> None:
    for _ in range(3):
        _turn(house)

    async def no_smaller():
        return None

    monkeypatch.setattr(model_fit, "_smaller_router", no_smaller)
    model_slots.HEADROOM.managed, model_slots.HEADROOM.server_slots = True, 3
    for mode, said in (("2", {"action": "one_at_a_time"}), ("1", None)):
        monkeypatch.setattr(settings, "ollama_parallel", mode)
        assert await model_fit.advice() == said


def test_a_window_change_starts_over(house, monkeypatch) -> None:
    for _ in range(3):
        _turn(house)
    monkeypatch.setattr(settings, "ollama_tool_num_ctx", 4096)
    assert not model_fit.thrashing()


def test_changing_a_model_starts_over(house, monkeypatch) -> None:
    for _ in range(3):
        _turn(house)
    assert model_fit.thrashing()
    monkeypatch.setattr(settings, "ollama_tool_model", "qwen3:4b-instruct-2507-q4_K_M")
    assert not model_fit.thrashing()


async def test_three_turns_are_noticed_fixed_and_said_once(house, helper, monkeypatch) -> None:  # noqa: F811
    """The house this is for: three questions that need both models."""
    import domovoi.router as router_mod
    from domovoi.tests.test_router import _FakeSessionRepo, _RecordingLogRepo

    async def ps(*_a, **_k):
        return house.rows()

    async def tags(*_a, **_k):
        return [{"name": ROUTER}, {"name": QA}]

    monkeypatch.setattr(ollama_mod, "_ps_or_none", ps)
    monkeypatch.setattr(ollama_mod, "tags_or_none", tags)
    client = _client(house.chat, url="http://ollama.test:11434", qa_model=QA, tool_model=ROUTER)
    client._cold_twin = client

    async def no_stream():
        return False

    monkeypatch.setattr(client, "_route_streams", no_stream)

    class _Repo(_RecordingLogRepo):
        rows: list[dict] = []

    monkeypatch.setattr(router_mod, "SessionRepository", _FakeSessionRepo)
    monkeypatch.setattr(router_mod, "IntentLogRepository", _Repo)
    monkeypatch.setattr(router_mod, "ConversationLogRepository", _Repo)
    monkeypatch.setattr(router_mod, "get_ollama_client", lambda: client)
    monkeypatch.setattr(settings, "ollama_cold_start_notice", True)
    monkeypatch.setattr(interim, "INTERIM_AFTER_SEC", 0.0)

    spoken: list[str] = []

    async def speak(text):
        spoken.append(text)
        return True

    for _ in range(3):
        response = await router_mod.route(
            Intent(transcript="what is the capital of mongolia", room_id="office"),
            Context(room_id="office", online=True, speak_interim=speak),
            None,
        )
        assert response.text == "Ulaanbaatar."

    assert spoken.count(interim.COLD_TEXT) == 1
    assert spoken[0] == interim.COLD_TEXT and set(spoken[1:]) == {interim.SLOW_TEXT}
    assert model_fit.thrashing()

    # Fixed by itself where Domovoi runs Ollama: one answer at a time.
    applied: list[int] = []

    async def fake_apply(self, n):
        applied.append(n)
        return True

    monkeypatch.setattr(model_slots.Headroom, "apply", fake_apply)
    head = model_slots.HEADROOM
    await head.check(_m(server_slots=3, loaded={QA: (4 * GIB, 4 * GIB)}))
    await _settle(1)
    assert applied == [1] and head.decision.reason == "models_dont_fit"
    assert (await model_fit.advice()) == {"action": "switching"}
    # ... and it stays at 1, with nothing loaded to tell from.
    model_fit.restarted()
    await head.check(_m(server_slots=1, loaded={}, mem_total_mib=128 * GIB, mem_available_mib=90 * GIB))
    assert head.decision.slots == 1 and head.target == 1
    # A day on, the ordinary rules decide again.
    head._no_fit = (head._no_fit[0], head._no_fit[1] - model_slots.NO_FIT_SEC - 1)
    await head.check(_m(server_slots=1, loaded={}, mem_total_mib=128 * GIB, mem_available_mib=90 * GIB))
    assert head.decision.reason != "models_dont_fit" and head.decision.slots == 1


async def test_the_house_check_offers_the_smaller_router(house, monkeypatch) -> None:
    from domovoi import smart_memory

    assert await house_check.check_voice_models(admin=True) is None
    for _ in range(3):
        _turn(house)

    async def smaller():
        return {"model": smart_memory.SMALL_TOOL_MODEL, "in_use": False, "installed": True,
                "download_gb": 2.5, "internet_off": False}

    async def tags(*_a, **_k):
        return [{"name": ROUTER, "size": 5_200_000_000}]

    monkeypatch.setattr(smart_memory, "smaller_model", smaller)
    monkeypatch.setattr(ollama_mod, "tags_or_none", tags)
    check = (await house_check.check_voice_models(admin=True)).public()
    assert check["tone"] == "warn" and check["fix"] == "#settings/models"
    assert "smaller routing model" in check["text"]
    household = (await house_check.check_voice_models(admin=False)).public()
    assert "fix" not in household and "graphics" not in household["text"]
    # Not installed and the internet off: nothing can be done, so nothing is said.

    async def unavailable():
        return {**await smaller(), "installed": False, "internet_off": True}

    monkeypatch.setattr(smart_memory, "smaller_model", unavailable)
    assert await house_check.check_voice_models(admin=True) is None


async def test_getting_ready_is_said_again_later(monkeypatch) -> None:
    monkeypatch.setattr(interim, "INTERIM_AFTER_SEC", 0.0)
    said: list[str] = []

    async def speak(text):
        said.append(text)
        return True

    async def turn(room):
        await interim.say(Context(room_id=room, speak_interim=speak), interim.COLD_TEXT)

    await turn("office")
    await turn("office")
    await turn("kitchen")
    interim._cold_said["office"] -= interim.COLD_AGAIN_SEC + 1
    await turn("office")
    assert said == [interim.COLD_TEXT, interim.SLOW_TEXT, interim.COLD_TEXT, interim.COLD_TEXT]
