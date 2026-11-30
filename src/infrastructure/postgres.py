from contextlib import asynccontextmanager
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from src.application.ports import StorageUnavailable
from src.domain.state import Subject


class PostgresTransaction:
    def __init__(self, connection, subject, state, per_minute, per_day):
        self.connection = connection
        self.subject = subject
        self.state = state
        self.per_minute = per_minute
        self.per_day = per_day

    async def register(self, update_id, digest):
        cursor = await self.connection.execute(
            """
            SELECT digest FROM cbt.inbox WHERE subject_id = %s AND update_id = %s
            """,
            (self.subject, update_id),
        )
        existing = {row[0] for row in await cursor.fetchall()}
        if digest in existing:
            return False, False
        await self.connection.execute(
            "INSERT INTO cbt.inbox (subject_id, update_id, digest) VALUES (%s, %s, %s)",
            (self.subject, update_id, digest),
        )
        return True, bool(existing)

    async def reserve_call(self, kind):
        # One transaction covers both shared provider limits across subjects and processes.
        await self.connection.execute("SELECT pg_advisory_xact_lock(48577123)")
        cursor = await self.connection.execute(
            """
            SELECT to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD'),
                   to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI')
            """
        )
        day, minute = await cursor.fetchone()
        cursor = await self.connection.execute(
            "SELECT bucket, count FROM cbt.call_budget WHERE bucket = ANY(%s)", ([day, minute],)
        )
        counts = dict(await cursor.fetchall())
        if counts.get(day, 0) >= self.per_day or counts.get(minute, 0) >= self.per_minute:
            return False
        await self.connection.execute(
            """
            INSERT INTO cbt.call_budget (bucket, count) VALUES (%s, 1), (%s, 1)
            ON CONFLICT (bucket) DO UPDATE SET count = cbt.call_budget.count + 1
            """,
            (day, minute),
        )
        await self.connection.execute("DELETE FROM cbt.call_budget WHERE bucket < %s", (day,))
        return True

    async def record_save(self, token, attempt_id):
        await self.connection.execute(
            "INSERT INTO cbt.save_attempt VALUES (%s, %s, %s, 'pending')",
            (self.subject, token, attempt_id),
        )

    async def finish_save(self, token, outcome):
        await self.connection.execute(
            "UPDATE cbt.save_attempt SET outcome = %s WHERE subject_id = %s AND token = %s",
            (outcome, self.subject, token),
        )

    async def save_status(self, token):
        cursor = await self.connection.execute(
            "SELECT outcome FROM cbt.save_attempt WHERE subject_id = %s AND token = %s",
            (self.subject, token),
        )
        row = await cursor.fetchone()
        return row[0] if row else None

    async def insert_card(self, attempt_id, episode, fields):
        await self.connection.execute(
            """
            INSERT INTO cbt.card (subject_id, attempt_id, episode, fields) VALUES (%s, %s, %s, %s)
            """,
            (self.subject, attempt_id, episode, Jsonb(fields)),
        )


class PostgresStore:
    def __init__(self, dsn, per_minute, per_day):
        self.pool = AsyncConnectionPool(
            dsn,
            min_size=0,
            max_size=5,
            open=False,
            timeout=4,
            kwargs={
                "prepare_threshold": None,
                "connect_timeout": 4,
            },
        )
        self.per_minute = per_minute
        self.per_day = per_day

    async def open(self):
        await self.pool.open()

    async def close(self):
        await self.pool.close()

    @asynccontextmanager
    async def transaction(self, subject):
        try:
            async with self.pool.connection() as connection, connection.transaction():
                await connection.execute("SET LOCAL statement_timeout = '4s'")
                await connection.execute("SET LOCAL lock_timeout = '3s'")
                await connection.execute(
                    "INSERT INTO cbt.subject (subject_id) VALUES (%s) ON CONFLICT DO NOTHING",
                    (subject,),
                )
                cursor = await connection.execute(
                    "SELECT state FROM cbt.subject WHERE subject_id = %s FOR UPDATE", (subject,)
                )
                state = Subject.model_validate((await cursor.fetchone())[0])
                tx = PostgresTransaction(connection, subject, state, self.per_minute, self.per_day)
                yield tx
                await connection.execute(
                    "UPDATE cbt.subject SET state = %s WHERE subject_id = %s",
                    (Jsonb(state.model_dump(mode="json")), subject),
                )
        except (psycopg.Error, PoolTimeout) as exc:
            raise StorageUnavailable from exc

    async def bind_new_uat_run(self, subject, destination):
        async with self.pool.connection() as connection, connection.transaction():
            cursor = await connection.execute(
                """
                UPDATE cbt.subject
                SET state = jsonb_set(state, '{uat_successor}', to_jsonb(%s::text))
                WHERE subject_id = %s
                    AND state->>'halted' = 'false'
                    AND state->>'denied' = 'true'
                    AND state->'draft' = 'null'::jsonb
                    AND state->'saving' = 'null'::jsonb
                    AND state->'safety_claim' = 'null'::jsonb
                    AND (state->>'uat_successor' IS NULL OR state->>'uat_successor' = %s)
                RETURNING 1
                """,
                (destination, subject, destination),
            )
            return await cursor.fetchone() is not None

    async def ready(self):
        try:
            async with self.pool.connection() as connection:
                cursor = await connection.execute("SELECT version FROM cbt.schema_migration")
                return [row[0] for row in await cursor.fetchall()] == ["0001"]
        except (psycopg.Error, PoolTimeout):
            return False


async def migrate(dsn: str, directory: Path) -> None:
    from hashlib import sha256

    connection = await psycopg.AsyncConnection.connect(dsn, connect_timeout=5)
    async with connection, connection.transaction():
        await connection.execute("SELECT pg_advisory_xact_lock(48577124)")
        await connection.execute("CREATE SCHEMA IF NOT EXISTS cbt")
        await connection.execute("REVOKE ALL ON SCHEMA cbt FROM PUBLIC")
        await connection.execute(
            """
            CREATE TABLE IF NOT EXISTS cbt.schema_migration (
                version text PRIMARY KEY, digest text NOT NULL
            )
            """
        )
        cursor = await connection.execute("SELECT version, digest FROM cbt.schema_migration")
        installed = dict(await cursor.fetchall())
        scripts = sorted(directory.glob("[0-9][0-9][0-9][0-9]_*.sql"))
        versions = [script.name[:4] for script in scripts]
        if not versions or len(set(versions)) != len(versions) or set(installed) - set(versions):
            raise ValueError("unexpected migration versions")
        for script, version in zip(scripts, versions, strict=True):
            source = script.read_bytes()
            digest = sha256(source).hexdigest()
            if version in installed:
                if installed[version] != digest:
                    raise ValueError("installed migration differs")
                continue
            await connection.execute(source.decode(), prepare=False)
            await connection.execute(
                "INSERT INTO cbt.schema_migration VALUES (%s, %s)", (version, digest)
            )
