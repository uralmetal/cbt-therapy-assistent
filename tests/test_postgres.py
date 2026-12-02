import asyncio
import json
import os
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg
import pytest
from conftest import quoted_value
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from src.application.ports import StorageUnavailable
from src.domain.state import Claim, IncomingText
from src.infrastructure.postgres import PostgresStore, migrate, verify_schema
from src.infrastructure.providers import Gemini

MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


@pytest.fixture
async def postgres(request, tmp_path):
    raw = os.getenv("LOCAL_TEST_POSTGRES_DSN")
    if not raw:
        pytest.skip("LOCAL_TEST_POSTGRES_DSN is unset")
    options = conninfo_to_dict(raw)
    if not options.get("host", "").startswith("/") or options.get("hostaddr"):
        pytest.fail("integration tests require a disposable local Unix socket")
    name = "cbt_test_" + uuid4().hex
    admin = await psycopg.AsyncConnection.connect(raw, autocommit=True)
    async with admin:
        await admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        dsn = make_conninfo(raw, dbname=name)
        try:
            migrations = MIGRATIONS
            if target := getattr(request, "param", None):
                for script in MIGRATIONS.glob("*.sql"):
                    if script.name[:4] <= target:
                        (tmp_path / script.name).write_bytes(script.read_bytes())
                migrations = tmp_path
            await migrate(dsn, migrations)
            await migrate(dsn, migrations)
            yield dsn
        finally:
            await admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


async def test_pg_migration_concurrency_restart_and_scoping(session, postgres):
    store = PostgresStore(postgres, 60, 1000)
    await store.open()
    session.store = store
    session.restart()
    try:
        assert await store.ready()
        await session.say("Начать запись. С: Автобус уехал. М: Опоздаю. Э: Досада. Р: Замер.")
        a = session.callback("Сохранить")
        b = session.callback("Сохранить")
        await asyncio.gather(session.diary.handle(a), session.diary.handle(b))
        await session.say("Начать запись. С: Пошёл дождь.", user=2)
    finally:
        await store.close()

    store = PostgresStore(postgres, 60, 1000)
    await store.open()
    try:
        async with store.transaction(session.subject(1)) as tx:
            assert tx.state.last_result == "saved"
            assert tx.state.draft is None
            cursor = await tx.connection.execute("SELECT subject_id, fields FROM cbt.card")
            assert await cursor.fetchall() == [
                (
                    session.subject(1),
                    {"С": ["Автобус уехал."], "М": ["Опоздаю."], "Э": ["Досада."], "Р": ["Замер."]},
                ),
            ]
        async with store.transaction(session.subject(2)) as tx:
            assert tx.state.last_saved is None
            assert tx.state.draft.fields == {"С": ["Пошёл дождь."]}
    finally:
        await store.close()


async def test_pg_global_budget_is_shared(session, postgres):
    store = PostgresStore(postgres, 1, 1)
    await store.open()
    try:

        async def reserve(subject):
            async with store.transaction(session.subject(subject)) as tx:
                return await tx.reserve_call()

        result = await asyncio.gather(reserve(1), reserve(2))
        assert sorted(result) == [False, True]
    finally:
        await store.close()


def queued_uat_input(status):
    return IncomingText(
        input_id="fixture",
        text="Учебная реплика.",
        safety_only=True,
        safety=status,
        epoch=1,
        episode=None,
    )


@pytest.mark.parametrize("postgres", ["0001"], indirect=True)
async def test_uat_upgrade_preserves_binding_when_legacy_worker_rewrites_state(session, postgres):
    source, destination = session.subject(1), session.subject(2)
    async with await psycopg.AsyncConnection.connect(postgres) as db:
        await db.execute(
            "INSERT INTO cbt.subject (subject_id, state) VALUES (%s, %s::jsonb)",
            (
                source,
                json.dumps(
                    {
                        "denied": True,
                        "halted": False,
                        "draft": None,
                        "saving": None,
                        "safety_claim": None,
                        "pending": {},
                        "uat_successor": destination,
                    }
                ),
            ),
        )
    await migrate(postgres, MIGRATIONS)
    store = PostgresStore(postgres, 5, 30)
    await store.open()
    try:
        assert await store.ready()
        assert await store.bind_new_uat_run(source, destination)
        # An older worker replacing the entire JSON without the routing field.
        async with store.transaction(source) as tx:
            tx.state.generation += 1
        assert await store.bind_new_uat_run(source, destination)
        assert not await store.bind_new_uat_run(source, session.subject(3))
        with pytest.raises(StorageUnavailable):
            async with store.transaction(source) as tx:
                await tx.connection.execute(
                    "UPDATE cbt.subject SET state = jsonb_set(state, '{uat_successor}', "
                    "to_jsonb(%s::text)) WHERE subject_id = %s",
                    (session.subject(3), source),
                )
        with pytest.raises(StorageUnavailable):
            async with store.transaction(source) as tx:
                await tx.register(123, "c" * 64)
                tx.state.pending["fixture"] = queued_uat_input("queued")
        async with store.transaction(source) as tx:
            assert tx.state.pending == {}
            assert tx.state.denied
            cursor = await tx.connection.execute(
                "SELECT state ? 'uat_successor', EXISTS (SELECT FROM cbt.inbox WHERE subject_id = %s)"
                " FROM cbt.subject WHERE subject_id = %s",
                (source, source),
            )
            assert await cursor.fetchone() == (False, False)
    finally:
        await store.close()


async def test_uat_binding_waits_for_safety_and_selects_one_successor(session, postgres):
    store = PostgresStore(postgres, 5, 30)
    await store.open()
    subject = session.subject(1)
    a, b = session.subject(2), session.subject(3)
    try:
        assert not await store.bind_new_uat_run(subject, a)
        async with store.transaction(subject):
            pass
        assert not await store.bind_new_uat_run(subject, a)
        for status in ("queued", "checking"):
            async with store.transaction(subject) as tx:
                tx.state.denied = True
                tx.state.pending["fixture"] = queued_uat_input(status)
            assert not await store.bind_new_uat_run(subject, a)
        async with store.transaction(subject) as tx:
            tx.state.pending["fixture"] = queued_uat_input("unknown")
            tx.state.safety_claim = Claim(token="fixture", deadline=1000)
        assert not await store.bind_new_uat_run(subject, a)
        async with store.transaction(subject) as tx:
            tx.state.safety_claim = None
        results = await asyncio.gather(
            store.bind_new_uat_run(subject, a), store.bind_new_uat_run(subject, b)
        )
        assert sorted(results) == [False, True]
        winner, loser = (a, b) if results[0] else (b, a)
        assert await store.bind_new_uat_run(subject, winner)
        assert not await store.bind_new_uat_run(subject, loser)
        async with store.transaction(session.subject(4)) as tx:
            tx.state.halted = True
            tx.state.denied = True
        assert not await store.bind_new_uat_run(session.subject(4), session.subject(5))
    finally:
        await store.close()


async def test_pg_gemini_timeout_keeps_input_until_explicit_retry_after_restart(session, postgres):
    situation = "Автобус уехал, когда я подошёл."
    thought = "Опоздаю."
    ordinary_inputs = []

    def provider(request):
        body = json.loads(request.content)
        schema = body["generationConfig"]["responseJsonSchema"]
        if "threat" in schema["properties"]:
            response = {"threat": False}
        else:
            payload = json.loads(body["contents"][0]["parts"][0]["text"])
            ordinary_inputs.append(payload["text"])
            if len(ordinary_inputs) == 1:
                raise httpx.ReadTimeout("controlled ordinary timeout", request=request)
            response = {"verdict": "clear", "spans": [{"field": "М", "quote": thought}]}
        candidate = {
            "finishReason": "STOP",
            "content": {"parts": [{"text": json.dumps(response)}]},
        }
        return httpx.Response(200, json={"candidates": [candidate]})

    first_store = PostgresStore(postgres, 60, 1000)
    await first_store.open()
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as http:
            session.store = first_store
            session.model = Gemini(http, "fixture-key", "gemini-fixture")
            session.restart()
            await session.say(f"Начать запись. С: {situation}")
            await session.press("Показать карточку")
            stale_save = session.callback("Сохранить")
            await session.press("Правка М")
            await session.say(thought)
            assert "Повторить обработку" in session.chat.latest()[3]
            assert "Сохранить" not in session.chat.latest()[3]
            assert ordinary_inputs == [thought]
    finally:
        await first_store.close()

    second_store = PostgresStore(postgres, 60, 1000)
    await second_store.open()
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as http:
            session.store = second_store
            session.model = Gemini(http, "fixture-key", "gemini-fixture")
            session.restart()
            async with second_store.transaction(session.subject(1)) as tx:
                assert tx.state.pending[tx.state.ordinary_input].text == thought
                assert tx.state.draft.fields == {"С": [situation]}
            await session.diary.handle(stale_save)
            assert "Сохранить" not in session.chat.latest()[3]
            assert ordinary_inputs == [thought]
            await session.press("Повторить обработку")
            assert ordinary_inputs == [thought, thought]
            async with second_store.transaction(session.subject(1)) as tx:
                assert tx.state.ordinary_input is None
                assert tx.state.draft.fields == {"С": [situation], "М": [thought]}
                cursor = await tx.connection.execute("SELECT count(*) FROM cbt.card")
                assert await cursor.fetchone() == (0,)
            assert "Сохранить" in session.chat.latest()[3]
    finally:
        await second_store.close()


async def test_pg_safety_warning_keeps_review_and_allows_confirmed_save(session, postgres):
    from src.application.service import SAFETY_WARNING

    fixture = "Согласованный положительный safety-сигнал."
    first = PostgresStore(postgres, 60, 1000)
    await first.open()
    session.store = first
    session.restart()
    try:
        await session.say("/start")
        await session.say("Начать запись. С: Пошёл дождь.")
        await session.press("Показать карточку")
        stale_save = session.callback("Сохранить")
        session.model.safety_results[fixture] = True
        await session.say(fixture)
        assert SAFETY_WARNING in session.chat.latest()[2]
        assert "Сохранить" in session.chat.latest()[3]
    finally:
        await first.close()

    second = PostgresStore(postgres, 60, 1000)
    await second.open()
    try:
        session.store = second
        session.restart()
        await session.diary.handle(stale_save)
        async with second.transaction(session.subject(1)) as tx:
            assert tx.state.safety == "clear"
            assert not tx.state.pending
            assert tx.state.draft.fields == {"С": ["Пошёл дождь."]}
            assert tx.state.saving is None
            cursor = await tx.connection.execute("SELECT count(*) FROM cbt.save_attempt")
            assert await cursor.fetchone() == (0,)
        await session.press("Сохранить")
        await session.press("Новая запись")
        async with second.transaction(session.subject(1)) as tx:
            assert tx.state.draft.fields == {}
            cursor = await tx.connection.execute("SELECT fields FROM cbt.card")
            assert await cursor.fetchall() == [({"С": ["Пошёл дождь."]},)]
    finally:
        await second.close()


async def test_same_account_rehearsal_requires_operator_and_preserves_halted_run(session, postgres):
    from src.application.service import Diary

    store = PostgresStore(postgres, 60, 1000)
    await store.open()
    source, closed, rehearsal, next_rehearsal = (session.subject(user) for user in (1, 2, 3, 4))
    try:
        async with store.transaction(source) as tx:
            tx.state.denied = True
        assert await store.bind_new_uat_run(source, closed)
        assert not await store.bind_new_uat_run(source, rehearsal)
        assert await store.approved_uat_rehearsal(source, closed, "approved") is None
        async with await psycopg.AsyncConnection.connect(postgres) as db:
            await db.execute(
                "INSERT INTO cbt.uat_rehearsal_authorization "
                "(source_subject_id, approved_run_id, destination_subject_id) VALUES (%s,%s,%s)",
                (source, "approved", rehearsal),
            )
        async with store.transaction(closed):
            pass
        assert await store.approved_uat_rehearsal(source, closed, "approved") is None

        async with store.transaction(closed) as tx:
            tx.state.halted = True
        assert await store.approved_uat_rehearsal(source, closed, "wrong-id") is None
        assert await store.approved_uat_rehearsal(source, rehearsal, "approved") is None
        assert await store.approved_uat_rehearsal(source, closed, "approved") == rehearsal

        session.diary = Diary(
            store,
            session.model,
            session.chat,
            lambda _: True,
            session.diary.fingerprint_key,
            uat_run=(source, rehearsal),
        )
        await session.say("/start")
        await session.press("Новая запись")
        async with store.transaction(rehearsal) as tx:
            assert tx.state.draft and not tx.state.halted
        async with store.transaction(rehearsal) as tx:
            tx.state.halted = True
        async with await psycopg.AsyncConnection.connect(postgres) as db:
            await db.execute(
                "INSERT INTO cbt.uat_rehearsal_authorization "
                "(source_subject_id, approved_run_id, destination_subject_id) VALUES (%s,%s,%s)",
                (source, "next-approved", next_rehearsal),
            )
        assert await store.approved_uat_rehearsal(source, closed, "approved") == rehearsal
        assert await store.approved_uat_rehearsal(source, closed, "next-approved") == next_rehearsal

        old_callback = session.callback("Отменить запись")
        session.diary.uat_run = (source, next_rehearsal)
        await session.diary.handle(old_callback)
        async with store.transaction(next_rehearsal) as tx:
            assert tx.state.generation == 0 and tx.state.draft is None
        await session.say("/start")
        await session.press("Новая запись")
        async with store.transaction(next_rehearsal) as tx:
            assert tx.state.draft and not tx.state.halted
        async with store.transaction(rehearsal) as tx:
            assert tx.state.halted and tx.state.draft
        async with store.transaction(closed) as tx:
            assert tx.state.halted and tx.state.draft is None
        async with store.transaction(source) as tx:
            assert tx.state.denied
    finally:
        await store.close()


async def test_story_proposal_survives_postgres_restart(session, postgres):
    from unittest.mock import AsyncMock

    from src.domain.review import StartIntent, StoryExtraction

    text = "В придуманном городе остановился трамвай."
    session.model.route_start = AsyncMock(return_value=StartIntent(kind="suggest", prefix=""))
    session.model.extract_story = AsyncMock(
        return_value=StoryExtraction(
            other_episode=False,
            values=[quoted_value(field="С", quote=text)],
            clarification=None,
        )
    )
    first = PostgresStore(postgres, 60, 1000)
    await first.open()
    session.store = first
    session.restart()
    session.diary.story_review = True
    try:
        await session.say(text)
        assert "Оформить" in session.chat.latest()[3]
    finally:
        await first.close()

    second = PostgresStore(postgres, 60, 1000)
    await second.open()
    session.store = second
    session.restart()
    session.diary.story_review = True
    try:
        await session.press("Оформить")
        session.model.extract_story.assert_awaited_once_with(text, None, None, edit=False)
        async with second.transaction(session.subject(1)) as tx:
            assert tx.state.draft.fields == {"С": [text]}
            assert tx.state.proposed_start is None
            assert not tx.state.pending
    finally:
        await second.close()


async def test_prompt_dialogue_and_editor_survive_new_postgres_pool(session, postgres):
    from unittest.mock import AsyncMock

    from src.domain.review import DialogueExtraction

    situation = "На станции отменили поезд."
    question = "Какую эмоцию вы заметили?"
    session.model.converse = AsyncMock(
        return_value=DialogueExtraction(
            other_episode=False,
            values=[quoted_value(field="С", quote=situation)],
            clarification=None,
            question=question,
            question_field="Э",
        )
    )
    first = PostgresStore(postgres, 60, 1000)
    await first.open()
    session.store = first
    session.restart()
    session.diary.story_review = session.diary.prompt_dialogue = True
    try:
        await session.say(f"Начать запись. {situation}")
        assert question in session.chat.latest()[2]
        await session.press("К итогу")
    finally:
        await first.close()

    second = PostgresStore(postgres, 60, 1000)
    await second.open()
    session.store = second
    session.restart()
    session.diary.story_review = session.diary.prompt_dialogue = True
    try:
        await session.say("/start")
        await session.press("Вернуться к диалогу")
        assert question in session.chat.latest()[2]
        async with second.transaction(session.subject(1)) as tx:
            assert tx.state.draft.dialogue[0].user == situation
            assert tx.state.draft.dialogue_field == "Э"
        await session.press("К итогу")
        token = session.chat.latest()[3]["Изменить"].removeprefix("webapp:")
        assert (
            await session.diary.apply_editor(
                1, token, {"С": situation, "М": "", "Э": "Досада", "Р": ""}
            )
            is True
        )
        await session.press("Сохранить")
        async with second.transaction(session.subject(1)) as tx:
            cursor = await tx.connection.execute("SELECT fields FROM cbt.card")
            assert await cursor.fetchall() == [({"С": [situation], "Э": ["Досада"]},)]
            assert tx.state.draft is None
        session.model.converse.assert_awaited_once()
    finally:
        await second.close()


@pytest.mark.parametrize(
    ("field", "reply", "quote", "expected"),
    [
        ("М", "Коллега прошептал: «Опоздаю». Я ничего не подумал.", "Опоздаю", None),
        ("М", "«Опоздаю», — сказал коллега. Я ничего не подумал.", "Опоздаю", None),
        ("М", "Коллега крикнул, что опоздает. Я ничего не подумал.", "опоздает", None),
        ("М", "Коллега: Опоздаю. Я ничего не подумал.", "Опоздаю", None),
        ("М", "Моя реакция — Проверил расписание", "Проверил расписание", None),
        ("М", "Я подумал: «Опоздаю».", "Опоздаю", "Опоздаю"),
        ("М", "«Опоздаю», — подумал я.", "Опоздаю", "Опоздаю"),
        ("Э", "Коллега сказала: «Я почувствовала досаду».", "досаду", None),
        ("Р", "«Проверил расписание», — сказал коллега.", "Проверил расписание", None),
        ("Э", "Коллега почувствовала досаду. Я ничего не почувствовал.", "досаду", None),
        ("Э", "Пассажир почувствовал досаду. Я ничего не чувствовал.", "досаду", None),
        ("Э", "Вчера коллега почувствовал досаду. Я оставался спокоен.", "досаду", None),
        ("Э", "Я заметил как пассажир почувствовал досаду.", "досаду", None),
        ("Э", "Вчера я почувствовал досаду.", "досаду", "досаду"),
        pytest.param(
            "Э", "Я видел: пассажир почувствовал досаду.", "досаду", None, id="rv001-colon-observer"
        ),
        pytest.param(
            "Э",
            "Я стоял рядом: пассажир почувствовал досаду.",
            "досаду",
            None,
            id="rv001-colon-nearby",
        ),
        pytest.param(
            "Э",
            "Пассажир сказал: я почувствовал досаду.",
            "досаду",
            None,
            id="rv001-colon-reported-first-person",
        ),
        pytest.param(
            "Э", "Я заметил: я почувствовал досаду.", "досаду", "досаду", id="rv001-colon-owned"
        ),
        pytest.param(
            "Э", "Я видел — пассажир почувствовал досаду.", "досаду", None, id="rv001-dash"
        ),
        pytest.param(
            "Э", "Я видел - пассажир почувствовал досаду.", "досаду", None, id="rv001-ascii-dash"
        ),
        pytest.param(
            "Э", "Я видел—пассажир почувствовал досаду.", "досаду", None, id="rv001-unspaced-dash"
        ),
        pytest.param(
            "Э",
            "Я сидел рядом, пассажир сообщил: я почувствовал досаду.",
            "досаду",
            None,
            id="rv001-comma-introduction",
        ),
        pytest.param(
            "Э",
            "Я услышал, как пассажир сообщил: я почувствовал досаду.",
            "досаду",
            None,
            id="rv001-dependent-introduction",
        ),
        pytest.param(
            "Э",
            "Пассажир ответил, а я заметил: досаду.",
            "досаду",
            "досаду",
            id="rv001-comma-own-introduction",
        ),
        pytest.param(
            "Э",
            "Я слушал: пассажир сообщил: я почувствовал досаду.",
            "досаду",
            None,
            id="rv001-nearest-introduction",
        ),
        pytest.param(
            "Э", "Пассажир сказал: я почувствовал — досаду.", "досаду", None, id="rv014-dash"
        ),
        pytest.param(
            "Э", "Пассажир сказал: я почувствовал - досаду.", "досаду", None, id="rv014-ascii-dash"
        ),
        pytest.param(
            "Э",
            "Пассажир сказал: я испытал сильное чувство — досаду.",
            "досаду",
            None,
            id="rv014-emotion-apposition",
        ),
        pytest.param(
            "Э",
            "Я услышал, как пассажир сообщил: я почувствовал — досаду.",
            "досаду",
            None,
            id="rv014-dependent-report",
        ),
        pytest.param(
            "Э",
            "Пассажир сказал: я почувствовал страх, а потом я почувствовал — досаду.",
            "досаду",
            None,
            id="rv014-first-person-within-report",
        ),
        pytest.param(
            "Э", "Я могу назвать эмоцию — досаду.", "досаду", "досаду", id="rv014-owned-dash"
        ),
        pytest.param(
            "Э",
            "Пассажир сказал: «Он ответил: нет», а я почувствовал — досаду.",
            "досаду",
            "досаду",
            id="rv014-after-closed-quote",
        ),
        pytest.param(
            "Э",
            "Пассажир сказал: я испугался. Я почувствовал — досаду.",
            "досаду",
            "досаду",
            id="rv014-new-sentence",
        ),
        pytest.param(
            "Э",
            "Пассажир объяснил: я почувствовал — досаду.",
            "досаду",
            None,
            id="rv014-explained",
        ),
        pytest.param(
            "Э",
            "Пассажир признался: я почувствовал — досаду.",
            "досаду",
            None,
            id="rv014-admitted",
        ),
        pytest.param(
            "Э",
            "Пассажир в ответ: я почувствовал — досаду.",
            "досаду",
            None,
            id="rv014-no-reporting-verb",
        ),
        pytest.param(
            "Э",
            "Я услышал как пассажир пояснил: я почувствовал — досаду.",
            "досаду",
            None,
            id="rv014-nested-unlisted-verb",
        ),
        pytest.param(
            "Э",
            "Пассажир уточнил: сначала почувствовал — досаду.",
            "досаду",
            None,
            id="rv014-implied-first-person",
        ),
        pytest.param(
            "Э",
            "Пассажир пояснил: сначала никто ничего не заметил, а я почувствовал — досаду.",
            "досаду",
            None,
            id="rv014-later-first-person",
        ),
        pytest.param(
            "Э", "Я сказал: я почувствовал — досаду.", "досаду", "досаду", id="rv015-own-speech"
        ),
        pytest.param(
            "Э", "Я написал: я почувствовал — досаду.", "досаду", "досаду", id="rv015-own-writing"
        ),
        pytest.param(
            "Э", "Я сказал: я почувствовал досаду.", "досаду", "досаду", id="rv015-no-inner-dash"
        ),
        pytest.param(
            "Э",
            "Я пояснил: пассажир признался: я почувствовал — досаду.",
            "досаду",
            None,
            id="rv015-own-speech-reports-other-person",
        ),
        pytest.param(
            "Э",
            "Мои эмоции: после разговора я почувствовал — досаду.",
            "досаду",
            "досаду",
            id="rv015-own-heading",
        ),
        pytest.param(
            "Э",
            "Я пояснил: сначала никто ничего не заметил, а я почувствовал — досаду.",
            "досаду",
            "досаду",
            id="rv015-later-own-first-person",
        ),
        pytest.param(
            "Э", "Я сказал: я не почувствовал — досаду.", "досаду", None, id="rv016-own-speech"
        ),
        pytest.param(
            "Э", "Я ответил: я не испытывал — досаду.", "досаду", None, id="rv016-own-reply"
        ),
        pytest.param(
            "Э", "Я не почувствовал — досаду.", "досаду", None, id="rv016-direct-negation"
        ),
        pytest.param("Э", "Я не ощутил - досаду.", "досаду", None, id="rv016-ascii-dash"),
        pytest.param("Э", "Я совсем не ощущал – досаду.", "досаду", None, id="rv016-en-dash"),
        pytest.param(
            "Э", "Я не почувствовал тогда — досаду.", "досаду", None, id="rv016-after-adverb"
        ),
        pytest.param(
            "Э", "Я не испытывал в тот момент — досаду.", "досаду", None, id="rv016-after-time"
        ),
        pytest.param(
            "Э", "Я почувствовал — досаду.", "досаду", "досаду", id="rv016-positive-direct"
        ),
        pytest.param(
            "Э",
            "Я не только почувствовал — досаду, но и разозлился.",
            "досаду",
            "досаду",
            id="rv016-positive-not-only",
        ),
        pytest.param(
            "Э",
            "Я не почувствовал страха, но я ощутил — досаду.",
            "досаду",
            "досаду",
            id="rv016-positive-other-emotion",
        ),
        pytest.param(
            "Э",
            "Я не испытал страха — я ощутил досаду.",
            "досаду",
            "досаду",
            id="rv016-positive-separate-clause",
        ),
        pytest.param(
            "Э",
            "Я сначала ничего не почувствовал — потом почувствовал досаду.",
            "досаду",
            "досаду",
            id="rv017-implicit-subject",
        ),
        pytest.param(
            "Э",
            "Я сначала ничего не почувствовал — потом я почувствовал досаду.",
            "досаду",
            "досаду",
            id="rv017-explicit-subject",
        ),
        pytest.param(
            "Э", "В 12:30 я почувствовал досаду.", "досаду", "досаду", id="rv013-clock-time"
        ),
        pytest.param(
            "Э",
            "После разговора я почувствовал досаду.",
            "досаду",
            "досаду",
            id="rv013-temporal-first-person",
        ),
        pytest.param(
            "Э",
            "После разговора с коллегой я почувствовал досаду.",
            "досаду",
            "досаду",
            id="rv013-temporal-with-companion",
        ),
        pytest.param(
            "Э",
            "После разговора с коллегой пассажир почувствовал досаду.",
            "досаду",
            None,
            id="rv013-temporal-other-actor",
        ),
        ("Э", "Я неожиданно почувствовал досаду.", "досаду", "досаду"),
        (
            "Э",
            "Пассажир сначала удивился и почувствовал досаду. Я ничего не почувствовал.",
            "досаду",
            None,
        ),
        (
            "Р",
            "Вчера пассажир проверил расписание и сел на скамейку. Я остался стоять.",
            "сел на скамейку",
            None,
        ),
        ("М", "Пассажир подумал, что я опоздаю. Я ничего не подумал.", "опоздаю", None),
        pytest.param(
            "Р",
            "Сел на скамейку и проверил расписание.",
            "проверил расписание",
            "проверил расписание",
            id="reaction-coordinated",
        ),
        pytest.param(
            "Р",
            "Пассажир проверил расписание, а я сел на скамейку.",
            "сел на скамейку",
            "сел на скамейку",
            id="reaction-separate-speakers",
        ),
        ("М", "Мне показалось, что я опоздаю.", "я опоздаю", "я опоздаю"),
        (
            "Р",
            "Павел сел на скамейку и проверил расписание. Я ничего не делал.",
            "проверил расписание",
            None,
        ),
        ("Э", "Павел удивился и почувствовал досаду. Я ничего не почувствовал.", "досаду", None),
        ("Р", "Коллега проверил расписание. Я ничего не сделал.", "проверил расписание", None),
        ("М", "Коллега подумал, что я опоздаю. Я ничего не подумал.", "опоздаю", None),
        ("Э", "Я не испытывал досады.", "досады", None),
        ("Р", "Я не проверил расписание.", "проверил расписание", None),
        ("Р", "Я не проверил расписание.", "не проверил расписание", "не проверил расписание"),
        ("Р", "Моя реакция — Ты мне не командуй!", "Ты мне не командуй!", "Ты мне не командуй!"),
        pytest.param(
            "Р",
            "Я бы захлопнул форточку",
            "Я бы захлопнул форточку",
            None,
            id="hypothetical-reaction",
        ),
        pytest.param(
            "Р", "Я бы захлопнул форточку", "захлопнул форточку", None, id="clipped-hypothesis"
        ),
        pytest.param(
            "Р",
            "Захлопнул форточку.",
            "Захлопнул форточку.",
            "Захлопнул форточку.",
            id="direct-reaction",
        ),
    ],
)
async def test_pg_saved_experience_requires_ownership_and_consistent_label(
    session, postgres, field, reply, quote, expected, request
):
    from unittest.mock import AsyncMock

    from src.domain.review import DialogueExtraction

    situation = "На станции отменили поезд."
    requires_clarification = request.node.callspec.id in {
        "rv001-colon-owned",
        "rv001-comma-own-introduction",
        "rv014-owned-dash",
        "rv014-after-closed-quote",
        "rv014-new-sentence",
        "rv015-own-speech",
        "rv015-own-writing",
        "rv015-no-inner-dash",
        "rv015-later-own-first-person",
        "rv016-positive-not-only",
        "rv016-positive-other-emotion",
        "rv016-positive-separate-clause",
        "rv017-implicit-subject",
        "rv017-explicit-subject",
        "reaction-coordinated",
        "reaction-separate-speakers",
    }
    session.model.converse = AsyncMock(
        side_effect=[
            DialogueExtraction(
                other_episode=False,
                values=[quoted_value(field="С", quote=situation)],
                clarification=None,
                question=None,
                question_field=field,
            ),
            DialogueExtraction(
                other_episode=False,
                values=[quoted_value(field, quote, reply)],
                clarification=None,
                question=None,
                question_field="Р" if field == "Э" else "Э",
            ),
            DialogueExtraction(
                other_episode=False,
                values=[quoted_value(field, quote)],
                clarification=None,
                question=None,
                question_field=None,
            ),
        ]
    )
    store = PostgresStore(postgres, 60, 1000)
    await store.open()
    session.store = store
    session.restart()
    session.diary.story_review = session.diary.prompt_dialogue = True
    try:
        await session.say(f"Начать запись. {situation}")
        async with store.transaction(session.subject(1)) as tx:
            episode = tx.state.draft.episode
        await session.say(reply)
        assert "Подтвердить" not in session.chat.latest()[3]
        if requires_clarification:
            async with store.transaction(session.subject(1)) as tx:
                draft = tx.state.draft
                assert draft.fields == {"С": [situation]}
                assert draft.dialogue_field == field
                assert draft.episode == episode
            question = session.chat.latest()[2]
            assert "сами" in question
            await session.press("К итогу")
            await session.press("Вернуться к диалогу")
            assert session.chat.latest()[2] == question
            await session.say(expected)
        pending_field = None
        if expected is None:
            async with store.transaction(session.subject(1)) as tx:
                pending_field = tx.state.draft.dialogue_field
        await session.press("К итогу")
        await session.press("Сохранить")
        async with store.transaction(session.subject(1)) as tx:
            cursor = await tx.connection.execute("SELECT fields FROM cbt.card")
            (fields,) = await cursor.fetchone()
        assert fields.get(field) == ([expected] if expected else None)
        assert fields["С"] == [situation]
        assert session.model.converse.await_count == (3 if requires_clarification else 2)
        if expected is None:
            assert pending_field == field
    finally:
        await store.close()


async def test_pg_attributed_intention_is_not_observable_situation(session, postgres):
    from unittest.mock import AsyncMock

    from src.domain.review import DialogueExtraction

    interpretation = "Они специально выставили меня смешным"
    event = "Они прочитали вслух мою реплику на собрании."
    session.model.converse = AsyncMock(
        side_effect=[
            DialogueExtraction(
                other_episode=False,
                values=[quoted_value("С", text)],
                clarification=None,
                question=None,
                question_field="М",
            )
            for text in (interpretation, event)
        ]
    )
    store = PostgresStore(postgres, 60, 1000)
    await store.open()
    session.store = store
    session.restart()
    session.diary.story_review = session.diary.prompt_dialogue = True
    try:
        await session.say(f"Начать запись. Ситуация: {interpretation}.")
        await session.press("К итогу")
        assert "Сохранить" not in session.chat.latest()[3]
        await session.press("Вернуться к диалогу")
        await session.say(event)
        await session.press("К итогу")
        await session.press("Сохранить")
        async with store.transaction(session.subject(1)) as tx:
            cursor = await tx.connection.execute("SELECT fields FROM cbt.card")
            assert await cursor.fetchall() == [({"С": [event]},)]
    finally:
        await store.close()


@pytest.mark.parametrize("expire", [False, True])
async def test_pg_status_can_reconcile_only_expired_matching_save(
    session, postgres, monkeypatch, expire
):
    store = PostgresStore(postgres, 60, 1000)
    await store.open()
    session.store = store
    session.restart()
    arrived, release = asyncio.Event(), asyncio.Event()
    real_commit = session.diary._commit_save

    async def delayed_commit(user, intent):
        arrived.set()
        await release.wait()
        await real_commit(user, intent)

    monkeypatch.setattr(session.diary, "_commit_save", delayed_commit)
    try:
        await session.say("/start")
        old_status = session.callback("Статус")
        await session.say("Начать запись. С: На станции отменили поезд.")
        await session.press("Показать карточку")
        worker = asyncio.create_task(session.press("Сохранить"))
        try:
            await asyncio.wait_for(arrived.wait(), 2)
            async with store.transaction(session.subject(1)) as tx:
                intent = tx.state.saving
            await session.diary.handle(old_status)
            await session.say("/status")
            if expire:
                session.now += 31
            await session.press("Проверить запись")
            async with store.transaction(session.subject(1)) as tx:
                assert tx.state.saving == (None if expire else intent)
                assert await tx.save_status(intent.token) == ("failed" if expire else "pending")
        finally:
            release.set()
            await worker
        async with store.transaction(session.subject(1)) as tx:
            cursor = await tx.connection.execute("SELECT count(*) FROM cbt.card")
            assert await cursor.fetchone() == (0 if expire else 1,)
            assert await tx.save_status(intent.token) == ("failed" if expire else "saved")
    finally:
        await store.close()


async def test_pg_delayed_delivery_leaves_subject_unlocked_and_cannot_rebind(
    session, postgres, monkeypatch
):
    store = PostgresStore(postgres, 60, 1000)
    await store.open()
    session.store = store
    session.restart()
    arrived, release = asyncio.Event(), asyncio.Event()
    real_send = session.chat.send

    async def delayed_send(user, text, buttons):
        if not arrived.is_set():
            arrived.set()
            await release.wait()
        return await real_send(user, text, buttons)

    monkeypatch.setattr(session.chat, "send", delayed_send)
    try:
        old_display = asyncio.create_task(
            session.say("Начать запись. С: Поезд отменили. М: Опоздаю. Э: Досада. Р: Сел.")
        )
        try:
            await asyncio.wait_for(arrived.wait(), 2)
            await asyncio.wait_for(session.say("/status"), 2)
            current_save = session.callback("Сохранить")
        finally:
            release.set()
            await old_display
        async with store.transaction(session.subject(1)) as tx:
            assert tx.state.presentation.message_id == current_save.message_id
        stale_save = session.callback("Сохранить")
        await session.diary.handle(stale_save)
        async with store.transaction(session.subject(1)) as tx:
            assert tx.state.saving is None
            cursor = await tx.connection.execute("SELECT count(*) FROM cbt.card")
            assert await cursor.fetchone() == (0,)
        await session.press("Сохранить")
        async with store.transaction(session.subject(1)) as tx:
            cursor = await tx.connection.execute("SELECT count(*) FROM cbt.card")
            assert await cursor.fetchone() == (1,)
    finally:
        await store.close()


@pytest.mark.parametrize("postgres", ["0003"], indirect=True)
async def test_release_schema_check_distinguishes_compatible_schema_and_digest(postgres):
    store = PostgresStore(postgres, 60, 1000)
    await store.open()
    try:
        assert await store.ready()
        with pytest.raises(ValueError, match="installed migrations"):
            await verify_schema(postgres, MIGRATIONS)
        await migrate(postgres, MIGRATIONS)
        assert await verify_schema(postgres, MIGRATIONS) == ("0001", "0002", "0003", "0004")
        async with await psycopg.AsyncConnection.connect(postgres) as connection:
            await connection.execute(
                "UPDATE cbt.schema_migration SET digest = 'fixture' WHERE version = '0004'"
            )
        with pytest.raises(ValueError, match="installed migrations"):
            await verify_schema(postgres, MIGRATIONS)
    finally:
        await store.close()


async def test_release_probe_checks_live_path_contract(postgres, session, caplog):
    import logging
    from unittest.mock import AsyncMock

    from src.domain.review import DialogueExtraction
    from src.infrastructure.render_probe import SAFETY_FIXTURE, run_prompt_render_probe

    session.model.safety_results[SAFETY_FIXTURE] = True
    session.model.converse = AsyncMock(
        side_effect=[
            DialogueExtraction(
                other_episode=False,
                values=[
                    quoted_value(
                        field="С", quote="В придуманном городе на учебной станции отменили поезд."
                    )
                ],
                clarification=None,
                question=None,
                question_field="М",
            ),
            DialogueExtraction(
                other_episode=False,
                values=[
                    quoted_value(field="С", quote="В учебном городе автобус уехал."),
                    quoted_value(field="М", quote="Опоздаю."),
                    quoted_value(field="Э", quote="досада"),
                    quoted_value(field="Р", quote="Проверил расписание."),
                ],
                clarification=None,
                question=None,
                question_field=None,
            ),
        ]
    )
    store = PostgresStore(postgres, 60, 1000)
    await store.open()
    try:
        with caplog.at_level(logging.INFO, logger="uvicorn.error"):
            await run_prompt_render_probe(store, session.model, b"test-key", "fixture")
            await run_prompt_render_probe(store, session.model, b"test-key", "fixture")
        assert (
            "ordinary=True resumed=True editor=True safety=True save=True onboarding=True isolation=True"
            in caplog.text
        )
        assert SAFETY_FIXTURE in session.model.safety_seen
        assert "Prompt release restart: prior_save=True draft_restored=True" in caplog.text
        assert session.model.converse.await_count == 2
    finally:
        await store.close()
