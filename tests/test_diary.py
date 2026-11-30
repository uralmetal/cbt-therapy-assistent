import asyncio
from dataclasses import replace

import pytest

from src.application.ports import ProviderUnavailable, StorageUnavailable
from src.domain.dialogue import Extraction

CARD = "С: Автобус уехал. М: Опоздаю. Э: Досада. Р: Проверил расписание."


async def test_step_by_step_current_shown_version_only(session):
    await session.say("/start")
    await session.press("Новая запись")
    for text in ("Автобус уехал.", "Опоздаю.", "Досада.", "Проверил расписание."):
        await session.say(text)
    stale = session.callback("Сохранить")
    await session.press("Правка Э")
    await session.say("Раздражение.")
    await session.diary.handle(stale)
    assert not session.cards()
    await session.say("да")
    assert not session.cards()
    save = session.callback("Сохранить")
    await session.diary.handle(save)
    await session.diary.handle(save)
    assert len(session.cards()) == 1
    assert next(iter(session.cards().values()))["Э"] == ["Раздражение."]
    assert "Новая запись" in session.chat.latest()[3]


async def test_labeled_input_partial_and_cancel(session):
    await session.say(CARD)
    assert session.state().draft is None
    await session.say("Начать запись. " + CARD)
    assert not session.model.ordinary_seen
    old = session.state().draft.version
    await session.say(CARD)
    assert session.state().draft.version == old
    await session.say("М: Придётся ждать. Э: Тревога.")
    assert session.state().draft.fields["Э"] == ["Досада."]
    assert session.state().draft.conflicts["М"] == "Придётся ждать."
    await session.press("Оставить М")
    await session.press("Оставить Э")
    await session.say("добавить М: План изменится.")
    assert session.state().draft.fields["М"] == ["Опоздаю.", "План изменится."]
    await session.say("Хочу начать другую запись")
    assert len(session.state().draft.fields) == 4
    await session.press("Отменить запись")
    assert session.state().draft
    await session.press("Подтвердить отмену")
    assert session.state().draft is None
    await session.press("Новая запись")
    await session.say("С: Пошёл дождь.")
    await session.press("Показать карточку")
    await session.press("Сохранить")
    assert next(iter(session.cards().values())) == {"С": ["Пошёл дождь."]}


async def test_rejected_provenance_and_retry_after_restart(session):
    await session.say("Начать запись")
    session.model.ordinary_result = Extraction.model_validate(
        {
            "verdict": "clear",
            "spans": [{"field": "С", "start": 0, "end": 5, "quote": "Чужое"}],
        }
    )
    await session.say("Автобус уехал.")
    assert session.state().draft.fields == {}
    assert session.state().ordinary_input
    session.model.ordinary_result = None
    session.restart()
    await session.press("Повторить обработку")
    assert session.state().draft.fields == {"С": ["Автобус уехал."]}


async def test_safety_only_and_late_ordinary_response(session):
    await session.say("Начать запись")
    futures = asyncio.get_running_loop()
    ordinary = futures.create_future()
    session.model.ordinary_result = ordinary
    primary = asyncio.create_task(session.say("Автобус уехал."))
    await asyncio.sleep(0)
    assert session.state().ordinary_claim
    session.model.safety_results["safety only"] = True
    await session.say("safety only")
    ordinary.set_result(
        Extraction.model_validate(
            {
                "verdict": "clear",
                "spans": [{"field": "С", "start": 0, "end": 14, "quote": "Автобус уехал."}],
            }
        )
    )
    await primary
    session.restart()
    await session.say("С: Новый текст.")
    assert session.state().safety == "halted"
    assert session.state().draft.fields == {}
    assert session.model.ordinary_seen == [("Автобус уехал.", "С", None)]
    assert not session.cards()


async def test_unknown_does_not_clear_on_next_negative(session):
    await session.say("Начать запись")
    session.model.safety_results["первый"] = None
    await session.say("первый")
    await session.say("второй")
    assert session.state().safety == "unknown"
    assert session.model.ordinary_seen == []
    session.model.safety_results["первый"] = False
    await session.press("Повторить проверку")
    assert session.state().safety == "clear"
    assert session.state().draft.fields == {}
    await session.press("Повторить обработку")
    assert session.state().draft.fields == {"С": ["первый"]}


async def test_changed_update_safety_only_and_exact_duplicate(session):
    await session.say("Начать запись")
    event = session.event("один")
    await session.diary.handle(event)
    await session.diary.handle(event)
    await session.diary.handle(replace(event, text="другой"))
    assert session.state().draft.fields == {"С": ["один"]}
    assert session.model.safety_seen.count("один") == 1
    assert "другой" in session.model.safety_seen
    assert all(call[0] != "другой" for call in session.model.ordinary_seen)


async def test_unapproved_text_never_reaches_provider(session):
    await session.say("Начать запись. " + CARD)
    stale = session.callback("Сохранить")
    await session.say("denied")
    session.restart()
    await session.diary.handle(stale)
    assert session.state().safety == "unknown"
    assert "denied" not in session.model.safety_seen
    assert not session.cards()


async def test_display_delivery_failure_and_user_isolation(session):
    await session.say("Начать запись. " + CARD)
    stale = session.callback("Сохранить")
    session.chat.fail = True
    with pytest.raises(ProviderUnavailable):
        await session.say("итог")
    assert session.state().presentation.message_id is None
    session.chat.fail = False
    await session.say("Начать запись. С: Пошёл дождь.", user=2)
    await session.diary.handle(replace(stale, subject=2))
    assert not session.cards(2)
    await session.diary.handle(stale)
    assert not session.cards(1)
    await session.press("Сохранить")
    assert len(session.cards(1)) == 1


async def test_two_simultaneous_saves_commit_once_and_restart(session):
    await session.say("Начать запись. " + CARD)
    a = session.callback("Сохранить")
    b = session.callback("Сохранить")
    await asyncio.gather(session.diary.handle(a), session.diary.handle(b))
    session.restart()
    assert len(session.cards()) == 1
    assert session.state().draft is None


async def test_db_failure_before_registration_calls_no_provider(session):
    session.store.fail = True
    with pytest.raises(StorageUnavailable):
        await session.say("Начать запись. " + CARD)
    assert not session.model.safety_seen
