import asyncio
from unittest.mock import AsyncMock

import pytest
from conftest import quoted_value

from src.domain.review import Clarification, StartIntent, StoryExtraction

SITUATION = "На станции отменили поезд."
THOUGHT = "Мне придётся изменить маршрут."
EMOTION = "Досада"
REACTION = "Я сел на скамейку."
STORY = f"{SITUATION} Моя мысль: {THOUGHT} Мои эмоции: {EMOTION} Мои реакции: {REACTION}"
FIELDS = {"С": [SITUATION], "М": [THOUGHT], "Э": [EMOTION], "Р": [REACTION]}


def result(values=(), question=None, *, other_episode=False):
    return StoryExtraction(
        other_episode=other_episode,
        values=[quoted_value(*item) for item in values],
        clarification=question,
    )


def enable_review(session, *, kind="suggest", extraction=None):
    session.diary.story_review = True
    session.model.route_start = AsyncMock(return_value=StartIntent(kind=kind, prefix=""))
    session.model.extract_story = AsyncMock(
        return_value=extraction
        if extraction is not None
        else result(
            [
                ("С", SITUATION, f"{SITUATION} Моя мысль:"),
                ("М", THOUGHT),
                ("Э", EMOTION),
                ("Р", REACTION),
            ]
        )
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
    await session.say(f"Начать запись. {situation} Мои реакции: {REACTION}")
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


async def test_reply_to_situation_keeps_unmarked_emotions_outside_card(session):
    situation = "Начальник при коллегах сделал замечание."
    response = f"{situation} Я почувствовала себя ужасно."
    enable_review(session, extraction=result([("С", situation), ("Э", "ужасно")]))
    await session.say("Начать запись")
    await session.say(response)
    session.model.extract_story.assert_awaited_once_with(response, "С", None, edit=False)
    assert session.state().draft.fields == {"С": [situation]}
    assert "вне карточки" in session.chat.latest()[2]
    assert "общее описание переживания" in session.chat.latest()[2]
    assert "Какая мысль" in session.chat.latest()[2]

    first = "Он считает меня некомпетентной"
    second = "Наверное, я плохо справляюсь со своей работой"
    session.model.extract_story.return_value = result(
        [("М", first), ("М", second)],
        Clarification(field="М", reason="mixed"),
    )
    await session.say(f"{first}. {second}.")
    assert session.state().draft.fields["М"] == [first, second]
    assert "Какая мысль" not in session.chat.latest()[2]
    assert "почувствовала себя ужасно" in session.chat.latest()[2]
    assert "Какую эмоцию" in session.chat.latest()[2]
    assert "Э" not in session.state().draft.fields
    await session.say("Я испытывала стыд и обиду.")
    assert session.state().draft.fields["Э"] == ["стыд", "обиду"]
    assert session.model.extract_story.await_count == 2


async def test_reply_to_situation_accepts_explicitly_headed_emotions(session):
    text = f"{SITUATION} Мои эмоции — стыд и обида."
    enable_review(session, extraction=result([("С", SITUATION), ("Э", "стыд и обида")]))
    await session.say("Начать запись")
    await session.say(text)
    assert session.state().draft.fields["Э"] == ["стыд", "обида"]
    assert "Какая мысль" in session.chat.latest()[2]


async def test_emotion_edit_from_review_extracts_names_without_overwriting_other_fields(session):
    enable_review(session)
    await session.say(f"Начать запись. {STORY}")
    stale = session.callback("Сохранить")
    await session.say("Исправь эмоцию - я испытывала стыд и обиду")
    assert session.state().draft.fields == {**FIELDS, "Э": ["стыд", "обиду"]}
    await session.diary.handle(stale)
    assert not session.cards()
    assert session.model.extract_story.await_count == 1
    assert "Сохранить" in session.chat.latest()[3]


async def test_marked_thought_that_names_anger_is_proposed_as_emotion(session):
    quote = "я зол на неё и на себя"
    enable_review(
        session,
        extraction=result(
            [("С", SITUATION), ("М", THOUGHT), ("М", quote), ("Р", REACTION)],
            Clarification(field="М", reason="mixed", quote=quote),
        ),
    )
    await session.say(
        f"Начать запись. {SITUATION} Мои мысли — {THOUGHT} {quote}. Мои реакции — {REACTION}"
    )
    assert session.state().draft.fields["М"] == [THOUGHT]
    assert "к полю «Эмоции»?" in session.chat.latest()[2]
    assert "Э" not in session.state().draft.fields
    await session.say("да")
    assert session.state().draft.fields["Э"] == [quote]


async def test_manual_emotion_recovery_cannot_copy_whole_sentence(session):
    from src.application.ports import ProviderUnavailable

    enable_review(session)
    await session.say(f"Начать запись. {STORY}")
    await session.press("Правка Э")
    sentence = "Во время разговора я испытывала смятение и стыд."
    session.model.extract_story.side_effect = ProviderUnavailable
    await session.say(sentence)
    await session.press("Внести принятую реплику в это поле")
    assert session.state().draft.fields["Э"] == [EMOTION]
    assert "названия эмоций" in session.chat.latest()[2]


async def test_emotion_list_keeps_short_user_qualifier(session):
    enable_review(session)
    await session.say(f"Начать запись. С: {SITUATION} Э: чувство злости на себя, вины.")
    assert session.state().draft.fields["Э"] == ["злости на себя", "вины"]
    session.model.extract_story.assert_not_awaited()


@pytest.mark.parametrize(
    "prefix",
    [
        "",
        "На станции отменили поезд.",
        "Хочу записать не ситуацию",
        "Новый эпизод",
        "Хочу записать эту ситуацию",
        "Я хочу сделать запись",
    ],
)
@pytest.mark.parametrize("confirmation", ["Оформить", "Отмена"])
async def test_unverified_router_start_requires_confirmation(session, prefix, confirmation):
    enable_review(session)
    lead = {
        "Хочу записать не ситуацию": "Хочу записать не ситуацию, а номер телефона. ",
        "Новый эпизод": "Новый эпизод сериала вышел в пятницу. ",
        "Хочу записать эту ситуацию": "Хочу записать эту ситуацию на диктофон. ",
        "Я хочу сделать запись": "Я хочу сделать запись на приём ко врачу. ",
    }.get(prefix, "На станции отменили поезд. ")
    source = lead + STORY
    session.model.route_start.return_value = StartIntent(kind="start", prefix=prefix)
    await session.say(source)
    assert session.state().draft is None
    assert session.state().proposed_start
    stale = session.callback("Оформить")
    await session.press(confirmation)
    if confirmation == "Оформить":
        session.model.extract_story.assert_awaited_once_with(source, None, None, edit=False)
        assert session.state().draft.fields == FIELDS
    else:
        session.model.extract_story.assert_not_awaited()
        assert session.state().draft is None
    await session.diary.handle(stale)
    assert session.model.extract_story.await_count == (confirmation == "Оформить")


async def test_explicit_request_to_write_in_own_smer_diary_does_not_need_confirmation(session):
    enable_review(session)
    prefix = "Пожалуйста, запиши это в мой дневник СМЭР."
    session.model.route_start.return_value = StartIntent(kind="start", prefix=prefix)
    await session.say(f"{prefix} {STORY}")
    assert session.state().proposed_start is None
    assert session.state().draft.fields == FIELDS
    session.model.extract_story.assert_awaited_once_with(STORY, None, None, edit=False)
