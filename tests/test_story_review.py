import asyncio
from unittest.mock import AsyncMock

from src.domain.review import Clarification, QuotedValue, StartIntent, StoryExtraction

SITUATION = "На станции отменили поезд."
THOUGHT = "Мне придётся изменить маршрут."
EMOTION = "Досада."
REACTION = "Я сел на скамейку."
STORY = f"{SITUATION} Моя мысль: {THOUGHT} Мои эмоции: {EMOTION} Мои реакции: {REACTION}"
FIELDS = {"С": [SITUATION], "М": [THOUGHT], "Э": [EMOTION], "Р": [REACTION]}


def result(values=(), question=None, *, other_episode=False):
    return StoryExtraction(
        other_episode=other_episode,
        values=[QuotedValue(field=field, quote=quote) for field, quote in values],
        clarification=question,
    )


def enable_review(session, *, kind="suggest", extraction=None):
    session.diary.story_review = True
    session.model.route_start = AsyncMock(return_value=StartIntent(kind=kind, prefix=""))
    session.model.extract_story = AsyncMock(
        return_value=extraction
        if extraction is not None
        else result((field, phrases[0]) for field, phrases in FIELDS.items())
    )


async def test_whole_story_after_explicit_start_has_one_extraction(session):
    enable_review(session)
    await session.say(f"Я хочу сделать новую запись в дневнике. {STORY}")
    assert session.state().draft.fields == FIELDS
    session.model.route_start.assert_not_awaited()
    session.model.extract_story.assert_awaited_once_with(STORY, None, None, edit=False)
    assert "Сохранить" in session.chat.latest()[3]
    assert not session.cards()
    await session.press("Сохранить")
    assert len(session.cards()) == 1


async def test_router_accepts_natural_intent_but_asks_for_situation(session):
    enable_review(session, kind="start")
    text = "Привет, хочу разобрать необычную ситуацию"
    session.model.route_start.return_value = StartIntent(kind="start", prefix=text)
    await session.say(text)
    assert "Что произошло" in session.chat.latest()[2]
    assert session.state().draft.fields == {}
    session.model.extract_story.assert_not_awaited()


async def test_story_without_intent_is_used_only_after_confirmation(session):
    enable_review(session)
    await session.say(STORY)
    assert session.state().draft is None
    proposal = session.state().proposed_start
    assert session.state().pending[proposal].text == STORY
    assert "Оформить этот рассказ" in session.chat.latest()[2]
    session.model.extract_story.assert_not_awaited()
    session.restart()
    session.diary.story_review = True
    await session.say("Да")
    assert session.state().draft.fields == FIELDS
    session.model.extract_story.assert_awaited_once_with(STORY, None, None, edit=False)
    assert session.model.safety_seen == [STORY, "Да"]
    assert session.state().proposed_start is None
    assert not session.state().pending


async def test_declined_story_does_not_create_draft_or_leave_payload(session):
    enable_review(session)
    await session.say(STORY)
    old_button = session.callback("Оформить")
    await session.press("Отмена")
    await session.diary.handle(old_button)
    assert session.state().draft is None
    assert not session.state().pending
    session.model.extract_story.assert_not_awaited()


async def test_yes_cannot_fill_an_open_question(session):
    enable_review(session, extraction=result([("С", SITUATION)]))
    await session.say(f"Начать запись. {SITUATION}")
    assert "Какая мысль" in session.chat.latest()[2]
    await session.say("да")
    assert session.state().draft.fields == {"С": [SITUATION]}
    assert session.model.extract_story.await_count == 1
    assert not session.cards()
    assert "Какая мысль" in session.chat.latest()[2]


async def test_yes_confirms_only_the_shown_verbatim_quote(session):
    quote = "Снова всё переносится."
    enable_review(
        session,
        extraction=result(
            [("С", SITUATION)], Clarification(field="М", reason="mixed", quote=quote)
        ),
    )
    await session.say(f"Начать запись. {SITUATION} {quote}")
    assert quote in session.chat.latest()[2]
    assert "Подтвердить" in session.chat.latest()[3]
    assert session.state().draft.fields == {"С": [SITUATION]}
    await session.say("да")
    assert session.state().draft.fields == {"С": [SITUATION], "М": [quote]}
    assert not session.cards()
    assert "Какую эмоцию" in session.chat.latest()[2]


async def test_story_keeps_grounded_fields_but_rejects_foreign_and_fabricated_quotes(session):
    situation = "Вчера коллега сказал: «Срок прошёл»."
    enable_review(
        session,
        extraction=result(
            [("С", situation), ("М", "Срок прошёл"), ("Э", "Тревога."), ("Р", REACTION)],
            Clarification(field="М", reason="author", quote="Срок прошёл"),
        ),
    )
    await session.say(f"Начать запись. {situation} {REACTION}")
    assert session.state().draft.fields == {"С": [situation], "Р": [REACTION]}
    assert "чьи это слова" in session.chat.latest()[2]
    assert "Подтвердить" not in session.chat.latest()[3]
    assert "Тревога" not in session.chat.latest()[2]


async def test_late_router_response_cannot_open_an_episode(session):
    enable_review(session)
    release = asyncio.get_running_loop().create_future()

    async def route(_):
        return await release

    session.model.route_start.side_effect = route
    task = asyncio.create_task(session.say(STORY))
    await asyncio.sleep(0)
    await session.say("Другая реплика")
    release.set_result(StartIntent(kind="start", prefix=""))
    await task
    assert session.state().draft is None
    session.model.extract_story.assert_not_awaited()
