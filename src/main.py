import asyncio
import logging
import os
import re
import sys
from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path

import httpx
from psycopg import Error as DatabaseError
from psycopg.conninfo import conninfo_to_dict

from src.application.service import Diary
from src.infrastructure.postgres import PostgresStore, migrate
from src.infrastructure.providers import Gemini, Telegram
from src.interfaces.http import create_app


def _required(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise ValueError(f"missing configuration: {name}")
    return value


def _dsn(name):
    try:
        value = _required(name)
        config = conninfo_to_dict(value)
    except (DatabaseError, ValueError):
        raise ValueError(f"invalid database configuration: {name}") from None
    if not config.get("host") or config.get("sslmode") != "verify-full":
        raise ValueError(f"{name} requires verified TLS")
    return value


def app_factory():
    # Provider URLs and database errors may contain credentials or input values.
    for logger in ("httpx", "httpcore", "psycopg", "psycopg.pool"):
        logging.getLogger(logger).disabled = True
    _required("APPROVED_PROFILE_ID")
    secret = _required("TELEGRAM_WEBHOOK_SECRET")
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", secret):
        raise ValueError("invalid webhook secret")
    allowed_raw = _required("TELEGRAM_ALLOWED_USER_IDS").split(",")
    if any(not re.fullmatch(r"[1-9][0-9]{0,18}", item.strip()) for item in allowed_raw):
        raise ValueError("invalid Telegram allowlist")
    allowed = frozenset(map(int, allowed_raw))
    if len(allowed) > 10 or any(user >= 2**63 for user in allowed):
        raise ValueError("invalid Telegram allowlist size or ID")
    hashes = frozenset(_required("APPROVED_TEXT_SHA256").split(","))
    if any(not re.fullmatch(r"[a-f0-9]{64}", item) for item in hashes):
        raise ValueError("invalid approved synthetic fixture digests")
    per_minute = int(_required("GEMINI_CALLS_PER_MINUTE"))
    per_day = int(_required("GEMINI_CALLS_PER_DAY"))
    if not 0 < per_minute <= per_day <= 10_000:
        raise ValueError("invalid provider budgets")
    token = _required("TELEGRAM_BOT_TOKEN")
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        raise ValueError("invalid Telegram configuration")
    fingerprint_key = _required("INBOX_HMAC_KEY")
    if not re.fullmatch(r"[a-f0-9]{64}", fingerprint_key):
        raise ValueError("invalid inbox key configuration")
    store = PostgresStore(_dsn("DATABASE_URL"), per_minute, per_day)
    http = httpx.AsyncClient(timeout=httpx.Timeout(4), trust_env=False)
    telegram = Telegram(http, token)
    gemini = Gemini(http, _required("GEMINI_API_KEY"), _required("GEMINI_MODEL"))
    diary = Diary(
        store,
        gemini,
        telegram,
        lambda text: sha256(text.encode()).hexdigest() in hashes,
        bytes.fromhex(fingerprint_key),
    )

    @asynccontextmanager
    async def lifespan(app):
        await store.open()
        try:
            yield
        finally:
            await store.close()
            await http.aclose()

    return create_app(
        diary,
        secret=secret,
        allowed=allowed,
        ready=store.ready,
        callback_ack=telegram.acknowledge_callback,
        lifespan=lifespan,
    )


if __name__ == "__main__":
    if sys.argv[1:] != ["migrate"]:
        raise SystemExit("usage: python -m src.main migrate")
    try:
        asyncio.run(migrate(_dsn("DATABASE_MIGRATION_URL"), Path("migrations")))
    except (DatabaseError, OSError, ValueError):
        raise SystemExit("migration failed") from None
