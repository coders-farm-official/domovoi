"""A Q&A answer that ends in a real question opens the follow-up mic
(owner, 2026-12-02).

Live turn #1352: the model answered "Could you remind me what's on your
mind?" and the room went back to waiting for the wake word, so the reply
needed the wake word again. Now such an answer sets ``expect_followup``
and the satellite listens for the reply. A filler closer ("Anything
else?") does not, and a long capture never does (domovoi/overheard.py).
An interrupted answer is the streaming layer's (it clears the flag).
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from domovoi.clients import letta, ollama
from domovoi.models import Context, Intent
from domovoi.tests.conftest import requires_db
from domovoi.uncertainty import answer_asks_user


@pytest.mark.parametrize("answer", [
    "Could you remind me what's on your mind?",
    "That sounds tiring. What are you cooking tonight?",
    "Which one did you mean, the red one or the blue one?",
    "Do you have a favourite colour?",
    "Sure. What should we call it?”",
])
def test_a_real_question_asks_the_person(answer: str) -> None:
    assert answer_asks_user(answer)


@pytest.mark.parametrize("answer", [
    "Paris is the capital of France. Anything else?",
    "Is there anything else I can help with?",
    "Happy to help. Is there something else you'd like to know?",
    "Does that help?",
    "Does that make sense?",
    "Would you like to know more about Mars?",
    "Would you like me to explain more?",
    "How else can I help?",
    "How can I help you today?",
    "Can I help with anything else?",
    "Let me know if you want more?",
    "Any other questions?",
])
def test_a_filler_closer_does_not(answer: str) -> None:
    assert not answer_asks_user(answer)


@pytest.mark.parametrize("answer", [
    "It's five o'clock.",
    "Why did the chicken cross the road? To get to the other side.",
    "I'm not up to date on that. Can I look that up for you?",
    "",
])
def test_no_question_at_the_end_is_not_one(answer: str) -> None:
    assert not answer_asks_user(answer)


def test_the_prompts_tell_the_model_not_to_close_with_filler() -> None:
    for prompt in (ollama.DEFAULT_SYSTEM_PROMPT, ollama.VOICE_QA_SYSTEM_PROMPT,
                   ollama.CHAT_SYSTEM_PROMPT):
        assert "filler question" in prompt
        assert "only when you need the person's answer" in prompt
    assert "filler questions" in letta._PERSONA_BLOCK


# ─── The router (database) ──────────────────────────────────────────────


def _ollama_answering(answer: str):
    from domovoi.clients.ollama import QAWithUncertainty

    class _Ollama:
        async def route(self, transcript, tool_schemas):
            return None

        async def qa(self, transcript, system_prompt=None, history=None):
            return answer

        async def qa_with_uncertainty(self, transcript, history=None, profile_prefix=None):
            return QAWithUncertainty(answer=answer, needs_verification=False,
                                     candidate_claim=None)

    return _Ollama()


async def _route(db_session, answer: str, ctx: Context):
    from domovoi.router import route

    with patch("domovoi.router.get_ollama_client", lambda: _ollama_answering(answer)):
        intent = Intent(transcript="i was just thinking out loud", room_id=ctx.room_id)
        response = await route(intent, ctx, db_session)
        await db_session.commit()
    return response


@requires_db
@pytest.mark.asyncio
async def test_a_real_question_opens_the_follow_up_mic(db_session) -> None:
    response = await _route(
        db_session, "Could you remind me what's on your mind?",
        Context(room_id="oq-r1", online=True),
    )
    assert response.matched_path == "qa"
    assert response.expect_followup is True
    # The model's own open question gets no "Say yes or no." after it.
    assert response.text == "Could you remind me what's on your mind?"


@requires_db
@pytest.mark.asyncio
async def test_a_filler_closer_does_not_open_the_mic(db_session) -> None:
    response = await _route(
        db_session, "Thinking out loud is good for you. Anything else?",
        Context(room_id="oq-r2", online=True),
    )
    assert response.matched_path == "qa"
    assert response.expect_followup is False


@requires_db
@pytest.mark.asyncio
async def test_a_long_capture_never_opens_the_mic_for_a_question(db_session) -> None:
    response = await _route(
        db_session, "Could you remind me what's on your mind?",
        Context(room_id="oq-r3", online=True, long_capture=True, answerable=False),
    )
    assert response.expect_followup is False


@requires_db
@pytest.mark.asyncio
async def test_a_typed_turn_has_no_mic_to_open(db_session) -> None:
    response = await _route(
        db_session, "Could you remind me what's on your mind?",
        Context(room_id="oq-r4", online=True, trigger="typed"),
    )
    assert response.expect_followup is False
