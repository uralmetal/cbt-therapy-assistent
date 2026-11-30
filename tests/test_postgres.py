import asyncio
import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from src.infrastructure.postgres import PostgresStore, migrate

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
