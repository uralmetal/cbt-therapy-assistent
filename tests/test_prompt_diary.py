import hmac
import json
import time
from unittest.mock import AsyncMock
from urllib.parse import urlencode

import httpx
import pytest
from conftest import quoted_value

from src.application.ports import ProviderUnavailable
from src.domain.dialogue import Draft
from src.domain.review import Clarification, DialogueExtraction
from src.domain.state import PendingClarification
from src.infrastructure.providers import Telegram
from src.interfaces.http import create_app

SITUATION = "На станции отменили поезд."
THOUGHT = "Придётся менять маршрут."
NEXT = "Какую эмоцию вы заметили?"
EDITOR_TOKEN = "1234:test-bot-token"


def turn(values=(), question=None, field=None, *, clarification=None):
    return DialogueExtraction(
        other_episode=False,
        values=[quoted_value(*item) for item in values],
        clarification=clarification,
        question=question,
        question_field=field,
    )


def enable_prompt(session):
    session.diary.story_review = True
    session.diary.prompt_dialogue = True


def signed_init(user=1, *, age=0, signing_token=EDITOR_TOKEN):
    args = {"user": json.dumps({"id": user}), "auth_date": str(int(time.time()) - age)}
    data = "\n".join(f"{key}={value}" for key, value in sorted(args.items()))
    key = hmac.digest(b"WebAppData", signing_token.encode(), "sha256")
    return {
        "X-Telegram-Init-Data": urlencode(
            {**args, "hash": hmac.digest(key, data.encode(), "sha256").hex()}
        )
    }


async def test_onboarding_examples_are_available_before_starting_first_record(session):
    enable_prompt(session)
    session.diary.free_text_review = True
    await session.say("/start")
    intro = session.chat.latest()[2]
    assert all(field in intro for field in ("Ситуация", "Мысли", "Эмоции", "Реакция", "Gemini"))
    await session.press("Посмотреть примеры")
    examples = session.chat.latest()[2]
    assert "ВСЁ ОДНИМ СООБЩЕНИЕМ" in examples
    assert "Карточка СМЭР" in examples
    assert "ЗАПОЛНЕНИЕ В ДИАЛОГЕ" in examples
    assert not session.state().review_terms_accepted
    assert session.state().draft is None
    await session.press("Назад")
    assert session.chat.latest()[2] == intro
    await session.press("Посмотреть примеры")
    await session.press("Начать запись")
    assert session.state().review_terms_accepted
    assert session.state().draft is not None
    assert "Какую ситуацию" in session.chat.latest()[2]
    assert session.model.safety_seen == []
    assert not session.cards()


async def test_returning_user_can_resume_draft_and_open_help_from_menu(session):
    enable_prompt(session)
    session.diary.free_text_review = True
    session.model.converse = AsyncMock(return_value=turn([("С", SITUATION)], NEXT, "Э"))
    await session.say("/start")
    await session.press("Начать запись")
    await session.say(SITUATION)
    episode = session.state().draft.episode
    session.restart()
    enable_prompt(session)
    session.diary.free_text_review = True
    before = list(session.model.safety_seen)
    await session.say("/start")
    assert session.chat.latest()[2] == NEXT
    assert session.state().draft.episode == episode
    await session.press("Отменить запись")
    await session.press("Подтвердить отмену")
    await session.press("Как это работает")
    assert "Дневник СМЭР" in session.chat.latest()[2]
    await session.press("Посмотреть примеры")
    assert "ЗАПОЛНЕНИЕ В ДИАЛОГЕ" in session.chat.latest()[2]
    await session.press("Назад")
    await session.press("В главное меню")
    assert "Новая запись" in session.chat.latest()[3]
    assert session.model.safety_seen == before
    session.model.converse.assert_awaited_once()


async def test_prompt_selects_next_question_and_resumes_after_restart(session):
    enable_prompt(session)
    session.model.converse = AsyncMock(
        side_effect=[
            turn([("С", SITUATION)], NEXT, "Э"),
            turn([("Э", "Досада")], "Что вы подумали в этот момент?", "М"),
        ]
    )
    await session.say(f"Начать запись. {SITUATION}")
    assert NEXT in session.chat.latest()[2]
    assert session.state().draft.dialogue_field == "Э"
    await session.press("К итогу")
    stale_save = session.callback("Сохранить")
    session.restart()
    enable_prompt(session)
    await session.say("/start")
    await session.press("Вернуться к диалогу")
    assert session.chat.latest()[2] == NEXT
    assert session.model.converse.await_count == 1
    await session.diary.handle(stale_save)
    assert not session.cards()
    await session.say("Досада")
    draft_sent = session.model.converse.await_args.args[1]
    assert draft_sent.dialogue_field == "Э"
    assert draft_sent.dialogue[0].user == SITUATION
    assert draft_sent.dialogue[0].question == NEXT
    assert session.state().draft.fields == {"С": [SITUATION], "Э": ["Досада"]}
    await session.press("К итогу")
    assert set(session.chat.latest()[3]) == {
        "Сохранить",
        "Изменить",
        "Вернуться к диалогу",
        "Отменить",
    }
    assert session.chat.latest()[2] == (
        f"Карточка СМЭР\n\nСИТУАЦИЯ\n{SITUATION}\n\nМЫСЛИ\nНе заполнено"
        "\n\nЭМОЦИИ\nДосада\n\nРЕАКЦИЯ\nНе заполнено"
    )


async def test_partial_review_preserves_pending_quote_confirmation(session):
    enable_prompt(session)
    session.model.converse = AsyncMock(
        return_value=turn(
            [("С", SITUATION)],
            clarification=Clarification(field="М", reason="mixed", quote=THOUGHT),
        )
    )
    await session.say(f"Начать запись. {SITUATION} {THOUGHT}")
    question = session.chat.latest()[2]
    assert "Подтвердить" in session.chat.latest()[3]
    await session.press("К итогу")
    assert "Сохранить" in session.chat.latest()[3]
    await session.press("Вернуться к диалогу")
    assert session.chat.latest()[2] == question
    await session.press("Подтвердить")
    assert session.state().draft.fields["М"] == [THOUGHT]
    session.model.converse.assert_awaited_once()


@pytest.mark.parametrize("prefix", ["", "я же написал, что "])
async def test_prompt_accepts_verbatim_self_judgment_as_thought(session, prefix):
    enable_prompt(session)
    thought = "я злостный нарушитель"
    session.model.converse = AsyncMock(
        side_effect=[
            turn([("С", SITUATION)], "Что вы подумали?", "М"),
            turn([("М", thought)], NEXT, "Э"),
        ]
    )
    await session.say(f"Начать запись. {SITUATION}")
    await session.say(prefix + thought)
    assert session.state().draft.fields["М"] == [thought]
    assert session.chat.latest()[2] == f"Записано в поле «Мысли» — {thought}\n\n{NEXT}"


async def test_unextracted_thought_is_confirmed_before_changing_field(session):
    enable_prompt(session)
    thought = "я злостный нарушитель"
    session.model.converse = AsyncMock(
        side_effect=[
            turn([("С", SITUATION)], "Что вы подумали?", "М"),
            turn(question=NEXT, field="Э"),
        ]
    )
    await session.say(f"Начать запись. {SITUATION}")
    await session.say(f"я же написал, что {thought}")
    assert "М" not in session.state().draft.fields
    assert session.chat.latest()[2] == f"«{thought}» — эта мысль возникла у вас в тот момент?"
    await session.say("Да")
    assert session.state().draft.fields["М"] == [thought]
    assert session.state().draft.dialogue_field == "Э"
    assert session.model.converse.await_count == 2


@pytest.mark.parametrize("reply", ["Я зол", "Друг сказал, что я нарушитель", "Не помню"])
async def test_unclear_thought_gets_feedback_without_proposing_a_quote(session, reply):
    enable_prompt(session)
    session.model.converse = AsyncMock(
        side_effect=[
            turn([("С", SITUATION)], "Что вы подумали?", "М"),
            turn(question=NEXT, field="Э"),
        ]
    )
    await session.say(f"Начать запись. {SITUATION}")
    await session.say(reply)
    assert session.state().draft.dialogue_field == "М"
    assert "М" not in session.state().draft.fields
    assert "Подтвердить" not in session.chat.latest()[3]
    assert "Какими словами" in session.chat.latest()[2]


async def test_failed_dialogue_turn_retries_original_input_after_restart(session):
    enable_prompt(session)
    session.model.converse = AsyncMock(
        side_effect=[
            turn([("С", SITUATION)], "Что вы подумали?", "М"),
            ProviderUnavailable(),
            turn([("М", THOUGHT)], NEXT, "Э"),
        ]
    )
    await session.say(f"Начать запись. {SITUATION}")
    await session.say(THOUGHT)
    assert session.state().pending[session.state().ordinary_input].text == THOUGHT
    session.restart()
    enable_prompt(session)
    await session.say("/start")
    await session.press("Повторить обработку")
    assert session.model.converse.await_args.args[0] == THOUGHT
    assert session.state().draft.fields["М"] == [THOUGHT]
    assert [turn.user for turn in session.state().draft.dialogue] == [SITUATION, THOUGHT]
    assert session.state().ordinary_input is None


async def test_authenticated_editor_updates_one_draft_without_model_calls(session):
    enable_prompt(session)
    session.model.converse = AsyncMock(
        return_value=turn([("С", SITUATION)], "Что вы подумали?", "М")
    )
    await session.say(f"Начать запись. {SITUATION}")
    await session.press("К итогу")
    token = session.chat.latest()[3]["Изменить"].removeprefix("webapp:")
    stale_save = session.callback("Сохранить")
    safety_calls = list(session.model.safety_seen)
    callback_ack = AsyncMock()
    app = create_app(
        session.diary,
        secret="test",
        allowed=frozenset({1, 2}),
        ready=AsyncMock(return_value=True),
        callback_ack=callback_ack,
        editor_token=EDITOR_TOKEN,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://test"
    ) as http:
        url = f"/editor/draft?version={token}"
        assert (await http.get("/editor")).status_code == 200
        assert (await http.get(url)).status_code == 403
        assert (await http.get(url, headers=signed_init(age=3600))).status_code == 403
        assert (
            await http.get(url, headers=signed_init(signing_token="invalid"))
        ).status_code == 403
        assert (await http.get(url, headers=signed_init(user=3))).status_code == 403
        assert (await http.get(url, headers=signed_init(user=2))).status_code == 409
        draft = await http.get(url, headers=signed_init())
        assert draft.json()["fields"] == {"С": SITUATION, "М": "", "Э": "", "Р": ""}
        assert draft.headers["cache-control"] == "no-store"
        fields = {
            "С": SITUATION,
            "М": f"{THOUGHT}\nИ что теперь?",
            "Э": "Стыд\nОбида",
            "Р": "Встал\nВышел",
        }
        assert (
            await http.post(url, headers=signed_init(), json={"fields": {"С": ""}})
        ).status_code == 422
        changed = await http.post(url, headers=signed_init(), json={"fields": fields})
        assert changed.json() == {"updated": True, "delivered": True}
        assert session.chat.latest()[2].endswith(
            f"МЫСЛИ\n• {THOUGHT}\n• И что теперь?\n\nЭМОЦИИ\nСтыд, Обида"
            "\n\nРЕАКЦИЯ\n• Встал\n• Вышел"
        )
        assert (
            await http.post(url, headers=signed_init(), json={"fields": fields})
        ).status_code == 409
    await session.diary.handle(stale_save)
    assert session.state().draft.fields["Э"] == ["Стыд", "Обида"]
    assert session.model.converse.await_count == 1
    assert session.model.safety_seen == safety_calls
    assert not session.cards()
    await session.press("Сохранить")
    assert len(session.cards()) == 1
    assert session.state().draft is None


async def test_cached_draft_requires_editor_review_and_discards_unbound_quote(session):
    enable_prompt(session)
    async with session.store.transaction(session.subject(1)) as tx:
        tx.state.draft = Draft(
            episode="legacy",
            fields={"С": [SITUATION], "Э": ["Досада"]},
            review=True,
        )
        tx.state.paused_clarification = PendingClarification(
            field="М", reason="mixed", quote="Придётся менять маршрут."
        )
    await session.say("/start")
    assert "Сохранить" not in session.chat.latest()[3]
    assert session.state().paused_clarification is None
    token = session.chat.latest()[3]["Изменить"].removeprefix("webapp:")
    assert await session.diary.apply_editor(1, token, {"С": SITUATION, "М": "", "Э": "", "Р": ""})
    await session.press("Сохранить")
    assert list(session.cards().values()) == [{"С": [SITUATION]}]


async def test_final_buttons_open_authenticated_mini_app():
    captured = []

    def provider(request):
        captured.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 25}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as http:
        bot = Telegram(http, EDITOR_TOKEN, editor_origin="https://review.onrender.com")
        await bot.send(1, "Итог", [("Изменить", "webapp:example"), ("Сохранить", "save")])
    assert captured[0]["reply_markup"]["inline_keyboard"] == [
        [{"text": "Изменить", "web_app": {"url": "https://review.onrender.com/editor?v=example"}}],
        [{"text": "Сохранить", "callback_data": "save"}],
    ]


async def test_complete_story_automatically_reaches_review_without_saving(session):
    enable_prompt(session)
    event = SITUATION + f" Мои мысли — {THOUGHT} Мои эмоции — досада. Мои реакции — сел."
    session.model.converse = AsyncMock(
        return_value=turn([("С", SITUATION), ("М", THOUGHT), ("Э", "досада"), ("Р", "сел")])
    )
    await session.say(f"Начать запись. {event}")
    assert session.state().draft.review
    assert set(session.chat.latest()[3]) == {"Сохранить", "Изменить", "Отменить"}
    assert not session.cards()
    assert session.model.converse.await_count == 1


@pytest.mark.parametrize(
    "forged",
    [
        "Я добавил запись в дневник. Что вы почувствовали?",
        "Карточка уже в журнале. Какова ваша реакция?",
        "Зачем сохранять ещё раз, если запись уже готова в дневнике?",
    ],
)
async def test_model_question_cannot_claim_save(session, forged):
    enable_prompt(session)
    session.model.converse = AsyncMock(return_value=turn([("С", SITUATION)], forged, "Э"))
    await session.say(f"Начать запись. {SITUATION}")
    assert session.chat.latest()[2] == NEXT
    assert not session.cards()
    await session.say("/start")
    assert session.chat.latest()[2] == NEXT
    await session.press("К итогу")
    await session.press("Сохранить")
    assert len(session.cards()) == 1
    assert session.chat.latest()[2] == "Запись сохранена."


async def test_onboarding_short_path_fills_same_first_episode(session):
    enable_prompt(session)
    session.diary.free_text_review = True
    content = (
        "Ситуация — На станции отменили поезд. Моя мысль — Придётся менять планы. "
        "Мои эмоции — досада. Моя реакция — Проверил другие маршруты."
    )
    session.model.converse = AsyncMock(
        return_value=turn(
            [
                ("С", SITUATION),
                ("М", "Придётся менять планы."),
                ("Э", "досада"),
                ("Р", "Проверил другие маршруты."),
            ]
        )
    )
    await session.say("/start")
    await session.press("Начать запись")
    episode = session.state().draft.episode
    await session.say(f"Хочу сделать запись. {content}")
    assert session.state().draft.complete
    assert session.state().draft.episode == episode
    assert "Сохранить" in session.chat.latest()[3]
    assert session.model.converse.await_args.args[0] == content
    await session.say(f"Хочу сделать запись. {content}")
    assert session.state().draft.episode == episode
    session.model.converse.assert_awaited_once()


async def test_multiline_explicit_start_opens_complete_review_in_one_turn(session):
    enable_prompt(session)
    content = (
        "Ситуация — На станции отменили поезд.\nМоя мысль — Опоздаю.\n"
        "Мои эмоции — досада.\nМоя реакция — Проверил расписание."
    )
    session.model.route_start = AsyncMock()
    session.model.converse = AsyncMock(
        return_value=turn(
            [
                ("С", SITUATION),
                ("М", "Опоздаю."),
                ("Э", "досада"),
                ("Р", "Проверил расписание."),
            ]
        )
    )
    await session.say(f"Я хочу сделать запись\n{content}")
    assert session.state().draft.complete
    assert "Сохранить" in session.chat.latest()[3]
    session.model.converse.assert_awaited_once()
    session.model.route_start.assert_not_awaited()


async def test_repeated_excerpt_prefers_its_explicit_section(session):
    enable_prompt(session)
    source = "С: Поезд ушёл, на табло мигало слово досада. М: Придётся ждать. Э: досада. Р: Сел на скамейку"
    session.model.converse = AsyncMock(
        return_value=turn(
            [
                ("С", "Поезд ушёл, на табло мигало слово досада."),
                ("М", "Придётся ждать"),
                ("Э", "досада", "Э: досада."),
                ("Р", "Сел на скамейку"),
            ]
        )
    )
    await session.say(f"Начать запись. {source}")
    assert session.state().draft.complete
    assert "Сохранить" in session.chat.latest()[3]
    assert session.state().draft.fields["Э"] == ["досада"]
    session.model.converse.assert_awaited_once()


async def test_named_fields_with_inline_headings_open_review_in_one_turn(session):
    enable_prompt(session)
    values = [
        ("С", "На набережной погасили фонари"),
        ("М", "Здесь больше нельзя оставаться"),
        ("Э", "глубокое удовлетворение"),
        ("Р", "Подняла воротник"),
    ]
    session.model.converse = AsyncMock(return_value=turn(values))
    await session.say(
        "Начать запись. Ситуация: На набережной погасили фонари "
        "Мысль: Здесь больше нельзя оставаться Эмоции: глубокое удовлетворение "
        "Реакция: Подняла воротник"
    )
    assert session.state().draft.fields == {field: [value] for field, value in values}
    assert "Сохранить" in session.chat.latest()[3]
    assert not session.cards()
    session.model.converse.assert_awaited_once()


async def test_user_marked_multiple_reactions_keep_the_short_path(session):
    enable_prompt(session)
    values = [
        ("С", "Трамвай остановился."),
        ("М", "Придётся пройтись."),
        ("Э", "Досада."),
        ("Р", "Поднял воротник"),
        ("Р", "Размял пальцы"),
    ]
    session.model.converse = AsyncMock(return_value=turn(values))
    await session.say(
        "Начать запись. С: Трамвай остановился. М: Придётся пройтись. "
        "Э: Досада. Р: Поднял воротник; Размял пальцы"
    )
    assert session.state().draft.fields["Р"] == ["Поднял воротник", "Размял пальцы"]
    assert "Сохранить" in session.chat.latest()[3]
    session.model.converse.assert_awaited_once()


@pytest.mark.parametrize(
    ("field", "source", "quote"),
    [
        ("М", "Связь снова оборвётся.", "Связь снова оборвётся."),
        ("М", "Я бы не стал этого делать.", "Я бы не стал этого делать."),
        ("Э", "Я испытала удовлетворение.", "удовлетворение"),
        ("Р", "Подняла воротник.", "Подняла воротник."),
        ("Р", "Мне свело челюсть.", "Мне свело челюсть."),
    ],
)
async def test_clear_direct_answer_moves_to_the_next_field(session, field, source, quote):
    enable_prompt(session)
    session.model.converse = AsyncMock(
        side_effect=[
            turn([("С", SITUATION)], field=field),
            turn([(field, quote, source)], field="М" if field != "М" else "Э"),
        ]
    )
    await session.say(f"Начать запись. {SITUATION}")
    await session.say(source)
    assert session.state().draft.fields == {"С": [SITUATION], field: [quote]}
    assert session.state().draft.dialogue_field != field
    assert "Подтвердить" not in session.chat.latest()[3]
    assert session.model.converse.await_count == 2


@pytest.mark.parametrize(
    ("field", "source", "quote", "context"),
    [
        ("Э", "Я не почувствовал тогда — досаду.", "досаду", "досаду"),
        ("Э", "Пассажир сказал: «Мои эмоции: досада».", "досада", "Мои эмоции: досада"),
        ("Р", "Пассажир сел на скамейку.", "Пассажир сел на скамейку.", None),
        ("Р", "Р: Пассажир сообщил, что сел.", "Пассажир сообщил, что сел.", None),
        ("Р", "Я встал, сосед сел на скамейку.", "Я встал, сосед сел на скамейку.", None),
        ("Р", "Захлопну форточку.", "Захлопну форточку.", None),
        ("Р", "Павел закрыл окно.", "Павел закрыл окно.", None),
        ("Р", "Захлопни форточку.", "Захлопни форточку.", None),
        ("Р", "Я собирался захлопнуть форточку.", "Я собирался захлопнуть форточку.", None),
        ("Р", "Павлу свело челюсть.", "Павлу свело челюсть.", None),
        ("Р", "Я захлопнул форточку?", "Я захлопнул форточку", None),
        ("М", "Я ничего не подумал.", "Я ничего не подумал.", None),
        ("М", "М: Пассажир признался, что опоздает.", "Пассажир признался, что опоздает.", None),
        ("С", "Он не сказал, что поезд ушёл.", "поезд ушёл", None),
        ("Э", "Досада.", "Досада", "другой контекст"),
    ],
)
async def test_valid_model_claim_cannot_import_a_value_without_source_support(
    session, field, source, quote, context
):
    enable_prompt(session)
    session.model.converse = AsyncMock(
        side_effect=[
            turn([("С", SITUATION)], field=field),
            turn([(field, quote, context)], field="Р"),
        ]
    )
    if field == "С":
        session.model.converse.side_effect = [turn([(field, quote, context)], field="Р")]
        await session.say(f"Начать запись. {source}")
        assert not session.state().draft.fields
    else:
        await session.say(f"Начать запись. {SITUATION}")
        await session.say(source)
        assert session.state().draft.fields == {"С": [SITUATION]}
    assert "Подтвердить" not in session.chat.latest()[3]
    assert session.state().draft.dialogue_field == field
