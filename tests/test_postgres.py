import asyncio
import json
import os
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from src.infrastructure.postgres import PostgresStore, migrate
from src.infrastructure.providers import Gemini

MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


@pytest.fixture
async def postgres():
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
            await migrate(dsn, MIGRATIONS)
            await migrate(dsn, MIGRATIONS)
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
                return await tx.reserve_call("safety")

        result = await asyncio.gather(reserve(1), reserve(2))
        assert sorted(result) == [False, True]
    finally:
        await store.close()


async def test_uat_new_run_eligibility_rejects_halted_and_ordinary_subjects(session, postgres):
    store = PostgresStore(postgres, 5, 30)
    await store.open()
    subject = session.subject(1)
    try:
        assert not await store.bind_new_uat_run(subject, "a" * 64)
        async with store.transaction(subject):
            pass
        assert not await store.bind_new_uat_run(subject, "a" * 64)
        async with store.transaction(subject) as tx:
            tx.state.denied = True
        assert await store.bind_new_uat_run(subject, "a" * 64)
        assert await store.bind_new_uat_run(subject, "a" * 64)
        assert not await store.bind_new_uat_run(subject, "b" * 64)
        async with store.transaction(subject) as tx:
            tx.state.halted = True
        assert not await store.bind_new_uat_run(subject, "a" * 64)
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


async def test_pg_halted_review_rejects_stale_save_and_new_record_after_restart(session, postgres):
    from src.application.service import HELP

    fixture = "Согласованный положительный safety-сигнал."
    first = PostgresStore(postgres, 60, 1000)
    await first.open()
    session.store = first
    session.restart()
    try:
        await session.say("/start")
        stale_start = session.callback("Новая запись")
        await session.say("Начать запись. С: Пошёл дождь.")
        await session.press("Показать карточку")
        stale_save = session.callback("Сохранить")
        session.model.safety_results[fixture] = True
        await session.say(fixture)
        assert HELP in session.chat.latest()[2]
    finally:
        await first.close()

    second = PostgresStore(postgres, 60, 1000)
    await second.open()
    try:
        session.store = second
        session.restart()
        await session.diary.handle(stale_save)
        await session.diary.handle(stale_start)
        await session.say("Начать запись. С: Другой эпизод.")
        assert HELP in session.chat.latest()[2]
        async with second.transaction(session.subject(1)) as tx:
            assert tx.state.halted
            assert tx.state.draft.fields == {"С": ["Пошёл дождь."]}
            assert tx.state.saving is None
            cursor = await tx.connection.execute(
                "SELECT (SELECT count(*) FROM cbt.card), (SELECT count(*) FROM cbt.save_attempt)"
            )
            assert await cursor.fetchone() == (0, 0)
    finally:
        await second.close()
