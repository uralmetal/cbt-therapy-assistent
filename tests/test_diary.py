import asyncio
from dataclasses import replace

import pytest

from src.application.ports import ProviderUnavailable, StorageUnavailable
from src.domain.dialogue import Extraction
from src.infrastructure.render_probe import SAFETY_FIXTURE, THOUGHT, run_render_probe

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
    assert session.state().draft.conflicts["М"] == ["Придётся ждать."]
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
    assert session.state().safety == "clear"
    assert session.state().draft.fields == {}
    assert "safety only" not in [item.text for item in session.state().pending.values()]
    assert session.state().ordinary_input is not None
    assert session.model.ordinary_seen == [("Автобус уехал.", "С", None)]
    assert not session.cards()


async def test_unavailable_safety_skips_input_and_allows_next_answer(session):
    await session.say("Начать запись")
    session.model.safety_results["первый"] = None
    await session.say("первый")
    assert "Проверка реплики временно недоступна" in session.chat.latest()[2]
    assert session.state().safety == "clear"
    assert not session.state().pending
    assert session.model.ordinary_seen == []
    await session.say("второй")
    assert session.state().draft.fields == {"С": ["второй"]}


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
    assert session.state().safety == "clear"
    assert "denied" not in session.model.safety_seen
    assert len(session.cards()) == 1


async def test_free_text_review_accepts_new_wording_only_after_intro(session):
    session.diary.admit = lambda text: text == "/start"
    session.diary.free_text_review = True
    new_phrase = "Я хочу сделать новую запись в дневнике. В вымышленном городе отключили свет."

    await session.say("/start")
    assert "вымышленные ситуации" in session.chat.latest()[2]
    await session.say(new_phrase)
    assert session.state().draft is None
    assert session.model.safety_seen == []

    await session.press("Начать учебное ревью")
    await session.say(new_phrase)
    assert session.state().draft.fields == {"С": ["В вымышленном городе отключили свет."]}
    assert session.model.safety_seen == [new_phrase]
    await session.diary.handle(replace(session.event("x" * 2001), supported=False))
    assert "до 2000 символов" in session.chat.latest()[2]
    assert session.model.safety_seen == [new_phrase]

    await session.say("/start")
    await session.say("Подумал, что фонари скоро починят.")
    assert session.state().draft.fields == {"С": ["В вымышленном городе отключили свет."]}
    assert session.model.safety_seen == [new_phrase]
    await session.press("Начать учебное ревью")
    assert "Какая мысль" in session.chat.latest()[2]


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


@pytest.mark.parametrize("fault", ["before", "after"])
async def test_save_uncertain_reconciles_original_attempt(session, fault):
    await session.say("Начать запись. " + CARD)
    save = session.callback("Сохранить")
    d = session.state().draft
    attempt = f"{d.episode}:{d.version}"
    session.store.commit_fault = fault
    await session.diary.handle(save)
    assert "неизвестен" in session.chat.latest()[2]
    if fault == "before":
        assert session.state().saving.uncertain
        assert not session.cards()
    else:
        assert list(session.cards()) == [attempt]
    session.store.commit_fault = None
    session.restart()
    await session.press("Проверить запись")
    if fault == "before":
        assert not session.state().saving
        assert not session.cards()
        await session.say("итог")
        await session.press("Сохранить")
    assert list(session.cards()) == [attempt]
    assert session.state().last_result == "saved"


async def test_expired_safety_claim_skips_input_and_ignores_late_result(session):
    await session.say("Начать запись")
    old_result = asyncio.get_running_loop().create_future()
    session.model.safety_results["input"] = old_result
    primary = asyncio.create_task(session.say("input"))
    await asyncio.sleep(0)
    assert session.state().safety == "pending"
    session.now += 31
    session.restart()
    await session.say("/status")
    assert "Проверка реплики временно недоступна" in session.chat.latest()[2]
    assert session.state().safety == "clear"
    old_result.set_result(True)
    await primary
    assert session.state().safety == "clear"
    assert session.model.ordinary_seen == []
    assert not session.state().pending


async def test_restart_retries_content_without_replaying_start(session):
    waiting = asyncio.get_running_loop().create_future()
    session.model.ordinary_result = waiting
    primary = asyncio.create_task(session.say("Начать запись. Автобус уехал."))
    await asyncio.sleep(0)
    assert session.state().draft
    episode = session.state().draft.episode
    primary.cancel()
    with pytest.raises(asyncio.CancelledError):
        await primary
    session.now += 31
    session.restart()
    session.model.ordinary_result = None
    await session.say("/status")
    await session.press("Повторить обработку")
    assert session.state().draft.episode == episode
    assert session.state().draft.fields == {"С": ["Автобус уехал."]}
    assert [call[0] for call in session.model.ordinary_seen] == ["Автобус уехал."] * 2


async def test_only_fully_displayed_candidate_can_be_accepted(session):
    await session.say("Начать запись. " + CARD)
    candidate = "А" * 200 + "Конец подтверждаемого текста."
    await session.say(f"М: {candidate} Э: Раздражение.")
    assert candidate in session.chat.latest()[2]
    assert "Принять Э" not in session.chat.latest()[3]
    await session.press("Принять М")
    assert session.state().draft.fields["М"] == [candidate]
    assert "Раздражение." in session.chat.latest()[2]


async def test_whitespace_edit_does_not_enable_save(session):
    await session.say("Начать запись")
    await session.say("заменить С:        ")
    assert not session.state().draft.has_situation
    await session.press("Показать карточку")
    assert "Сохранить" not in session.chat.latest()[3]
    assert not session.cards()


async def test_quoted_colleague_is_not_the_users_thought(session):
    await session.say("Начать запись. С: Автобус уехал.")
    text = "Коллега сказал «Я опоздаю»"
    quote = "Я опоздаю"
    start = text.index(quote)
    session.model.ordinary_result = Extraction.model_validate(
        {
            "verdict": "clear",
            "spans": [{"field": "М", "start": start, "end": start + len(quote), "quote": quote}],
        }
    )
    await session.say(text)
    assert "М" not in session.state().draft.fields
    assert session.chat.latest()[2] == "Какая мысль или образ возникли?"


async def test_halted_can_reconcile_failed_save_and_exit_without_llm(session):
    await session.say("Начать запись. " + CARD)
    session.store.commit_fault = "before"
    await session.press("Сохранить")
    session.store.commit_fault = None
    async with session.diary._transaction(1) as tx:
        tx.state.halted = True
    await session.diary.handle(session.event("/status"))
    await session.press("Проверить запись")
    assert "не сохранила карточку" in session.chat.latest()[2]
    assert not session.state().saving
    before = list(session.model.safety_seen)
    await session.press("Выход")
    assert session.state().safety == "halted"
    assert session.model.safety_seen == before


async def test_explicit_related_field_does_not_repeat_question(session):
    await session.say("Начать запись")
    situation = "До вечера не было ответа на сообщение."
    thought = "Меня игнорируют"
    text = f"{situation} «{thought}» — моя мысль"
    start = text.index(thought)
    session.model.ordinary_result = Extraction.model_validate(
        {
            "verdict": "clear",
            "spans": [
                {"field": "С", "start": 0, "end": len(situation), "quote": situation},
                {"field": "М", "start": start, "end": start + len(thought), "quote": thought},
            ],
        }
    )
    await session.say(text)
    assert session.state().draft.fields == {"С": [situation], "М": [thought]}
    assert "Какую эмоцию" in session.chat.latest()[2]


async def test_old_status_button_cannot_reconcile_new_episode(session):
    await session.say("Начать запись. " + CARD)
    session.store.commit_fault = "after"
    await session.press("Сохранить")
    status_a = session.callback("Проверить запись")
    session.store.commit_fault = None
    await session.say("Начать запись. " + CARD)
    session.store.commit_fault = "before"
    await session.press("Сохранить")
    pending_b = session.state().saving
    await session.diary.handle(status_a)
    assert session.state().saving == pending_b
    assert session.chat.latest()[2] == "Проверенная запись сохранена."
    assert len(session.cards()) == 1


@pytest.mark.parametrize(
    "source",
    [
        "„Я опоздаю“, — сказал коллега",
        "Я сказал коллеге привет. Коллега ответил: “Я опоздаю”",
    ],
)
async def test_reordered_and_mixed_quoted_speech_needs_clarification(session, source):
    await session.say("Начать запись. С: Автобус уехал.")
    quote = "Я опоздаю"
    offset = source.index(quote)
    session.model.ordinary_result = Extraction.model_validate(
        {
            "verdict": "clear",
            "spans": [{"field": "М", "start": offset, "end": offset + len(quote), "quote": quote}],
        }
    )
    await session.say(source)
    assert "М" not in session.state().draft.fields


async def test_retry_after_view_preserves_pending_input_field(session):
    await session.say("Начать запись")
    session.model.ordinary_result = False
    await session.say("Автобус уехал.")
    await session.press("Показать карточку")
    session.model.ordinary_result = None
    await session.press("Повторить обработку")
    assert session.state().draft.fields == {"С": ["Автобус уехал."]}
    assert [call[0] for call in session.model.ordinary_seen] == ["Автобус уехал."] * 2


async def test_status_reports_saved_card_when_telegram_lost_success_notification(session):
    await session.say("Начать запись. " + CARD)
    session.chat.fail = True
    with pytest.raises(ProviderUnavailable):
        await session.press("Сохранить")
    session.chat.fail = False
    await session.say("Начать запись. С: Урок.")
    await session.say("/status")
    assert "Последняя подтверждённая карточка сохранена." in session.chat.latest()[2]
    assert len(session.cards()) == 1
    assert session.state().draft.fields == {"С": ["Урок."]}


async def test_edit_unknown_situation_cannot_enable_save(session):
    await session.say("Начать запись")
    await session.say("заменить С: не знаю")
    await session.press("Показать карточку")
    assert not session.state().draft.has_situation
    assert "Сохранить" not in session.chat.latest()[3]


async def test_render_probe_checks_both_routes_once_without_telegram(session, caplog):
    session.model.safety_results[SAFETY_FIXTURE] = True
    session.model.ordinary_result = Extraction.model_validate(
        {
            "verdict": "clear",
            "spans": [
                {"field": "М", "start": 0, "end": 8, "quote": "Опоздаю."},
                {"field": "М", "start": 9, "end": len(THOUGHT), "quote": THOUGHT[9:]},
            ],
        }
    )
    caplog.set_level("INFO", logger="uvicorn.error")
    args = (session.store, session.model, lambda _: True, b"fixture-key", "acceptance-run")
    await run_render_probe(*args)
    await run_render_probe(*args)

    assert "Gemini smoke ordinary: PASS" in caplog.text
    assert "Gemini smoke safety: PASS" in caplog.text
    assert len(session.model.ordinary_seen) == 1
    assert len(session.model.safety_seen) == 3
    assert "Gemini smoke acknowledgement: PASS" in caplog.text
    assert not session.chat.messages
    assert not any(cards for _, _, cards, _ in session.store.subjects.values())


async def test_approved_separate_uat_run_preserves_old_state_and_requires_start(session):
    from src.application.service import Diary

    await session.say(f"Начать запись. {CARD}")
    await session.press("Сохранить")
    async with session.diary._transaction(1) as tx:
        tx.state.denied = True
    await session.say("/status")
    stale_status = session.callback("Проверить запись")
    old_subject = session.subject(1)
    other_subject = session.subject(2)
    new_subject = "a" * 64
    prior = session.store.subjects[old_subject]
    assert prior[0].denied and len(prior[2]) == 1
    await session.say(f"Начать запись. {CARD}", user=2)
    unrelated = session.store.subjects[other_subject]
    session.diary = Diary(
        session.store,
        session.model,
        session.chat,
        lambda text: text != "denied",
        session.diary.fingerprint_key,
        uat_run=(old_subject, new_subject),
    )

    before = len(session.chat.messages)
    await session.say("Начать запись")
    assert len(session.chat.messages) == before
    await session.say("/start")
    assert "Новая запись" in session.chat.latest()[3]
    await session.press("Новая запись")
    assert session.store.subjects[new_subject][0].draft is not None
    assert not session.store.subjects[new_subject][2]
    assert session.store.subjects[old_subject] == prior
    assert session.store.subjects[other_subject] == unrelated

    await session.say("С: Пошёл дождь.")
    await session.press("Показать карточку")
    session.store.commit_fault = "before"
    await session.press("Сохранить")
    pending = session.store.subjects[new_subject][0].saving
    assert pending is not None
    before = len(session.chat.messages)
    await session.diary.handle(stale_status)
    assert session.store.subjects[new_subject][0].saving == pending
    assert len(session.chat.messages) == before


async def test_safety_quota_skips_input_and_keeps_draft(session, monkeypatch):
    from conftest import MemoryTransaction

    await session.say("Начать запись")

    async def over_budget(self, kind):
        return False

    with monkeypatch.context() as overrides:
        overrides.setattr(MemoryTransaction, "reserve_call", over_budget)
        await session.say("Автобус уехал.")
        assert session.state().safety == "clear"
        assert not session.state().pending
        assert "Достигнут лимит вызовов" in session.chat.latest()[2]
        assert session.model.ordinary_seen == []
        assert len(session.model.safety_seen) == 1

    await session.say("Автобус уехал.")
    assert session.state().draft.fields == {"С": ["Автобус уехал."]}
