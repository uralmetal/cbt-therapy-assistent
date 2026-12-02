import asyncio
import hmac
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

from src.application.ports import ProviderUnavailable
from src.application.service import Diary
from src.domain.events import subject_key
from src.infrastructure.postgres import PostgresStore, migrate, verify_schema
from src.infrastructure.providers import Gemini, Telegram
from src.infrastructure.render_probe import (
    run_prompt_render_probe,
    run_render_probe,
    run_story_render_probe,
)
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
    hash_config = _required("APPROVED_TEXT_SHA256")
    hashes = frozenset(hash_config.split(","))
    if any(not re.fullmatch(r"[a-f0-9]{64}", item) for item in hashes):
        raise ValueError("invalid approved synthetic fixture digests")
    per_minute = int(_required("GEMINI_CALLS_PER_MINUTE"))
    per_day = int(_required("GEMINI_CALLS_PER_DAY"))
    if not 0 < per_minute <= per_day <= 10_000:
        raise ValueError("Gemini budgets must satisfy 0 < calls/minute <= calls/day <= 10000")
    token = _required("TELEGRAM_BOT_TOKEN")
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        raise ValueError("invalid Telegram configuration")
    fingerprint_key = _required("INBOX_HMAC_KEY")
    if not re.fullmatch(r"[a-f0-9]{64}", fingerprint_key):
        raise ValueError("invalid inbox key configuration")
    bot_username = os.environ.get("TELEGRAM_WEBHOOK_BOT_USERNAME", "").strip().casefold()
    render_origin = os.environ.get("RENDER_EXTERNAL_URL", "").rstrip("/")
    if bot_username and (
        not re.fullmatch(r"[a-z0-9_]{5,32}", bot_username)
        or not re.fullmatch(r"https://[a-z0-9][a-z0-9-]*\.onrender\.com", render_origin)
    ):
        raise ValueError("invalid automatic Telegram webhook configuration")
    runtime_dsn = _dsn("DATABASE_URL")
    store = PostgresStore(runtime_dsn, per_minute, per_day)
    http = httpx.AsyncClient(timeout=httpx.Timeout(4), trust_env=False)
    prompt_dialogue = os.environ.get("CBT_PROMPT_DIALOGUE", "0").strip()
    if prompt_dialogue not in {"0", "1"}:
        raise ValueError("invalid prompt dialogue mode")
    if prompt_dialogue == "1" and not re.fullmatch(
        r"https://[a-z0-9][a-z0-9-]*\.onrender\.com", render_origin
    ):
        raise ValueError("Telegram editor requires Render HTTPS origin")
    telegram = Telegram(http, token, editor_origin=render_origin if prompt_dialogue == "1" else "")
    gemini = Gemini(http, _required("GEMINI_API_KEY"), _required("GEMINI_MODEL"))

    def admit(text):
        return sha256(text.encode()).hexdigest() in hashes

    key = bytes.fromhex(fingerprint_key)
    uat_source = os.environ.get("CBT_UAT_NEW_RUN_SUBJECT", "").strip()
    uat_run_id = os.environ.get("CBT_UAT_NEW_RUN_ID", "").strip()
    rehearsal_id = os.environ.get("CBT_UAT_REHEARSAL_ID", "").strip()
    if rehearsal_id and (
        not uat_source or not uat_run_id or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", rehearsal_id)
    ):
        raise ValueError("invalid approved UAT rehearsal configuration")
    uat_run = None
    if uat_source or uat_run_id:
        if (
            not re.fullmatch(r"[a-f0-9]{64}", uat_source)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", uat_run_id)
            or uat_source not in {subject_key(user, key) for user in allowed}
            or not admit("/start")
        ):
            raise ValueError("invalid approved UAT run configuration")
        destination = hmac.digest(key, f"uat-run:{uat_source}:{uat_run_id}".encode(), "sha256")
        uat_run = (uat_source, destination.hex())
    free_text_review = os.environ.get("CBT_SYNTHETIC_FREE_TEXT_REVIEW", "0").strip()
    if free_text_review not in {"0", "1"}:
        raise ValueError("invalid synthetic review mode")
    story_review = os.environ.get("CBT_STORY_REVIEW", "0").strip()
    if story_review not in {"0", "1"}:
        raise ValueError("invalid story review mode")
    diary = Diary(
        store,
        gemini,
        telegram,
        admit,
        key,
        uat_run=uat_run,
        free_text_review=free_text_review == "1",
        story_review=story_review == "1" or prompt_dialogue == "1" or free_text_review == "1",
        prompt_dialogue=prompt_dialogue == "1",
    )
    probe_id = os.environ.get("CBT_RENDER_PROBE_ID", "").strip()

    @asynccontextmanager
    async def lifespan(app):
        await store.open()
        try:
            log = logging.getLogger("uvicorn.error")
            log.info(
                "Approved UAT fixtures: count=%s config_sha256=%s",
                len(hashes),
                sha256(hash_config.encode()).hexdigest(),
            )
            if diary.free_text_review:
                log.info("Synthetic free-text review enabled for approved Telegram accounts")
            if diary.story_review:
                log.info("Intent routing and whole-story extraction enabled")
            if diary.prompt_dialogue:
                log.info("Prompt-driven diary and Telegram editor enabled")
            if uat_run:
                if rehearsal_id:
                    destination = await store.approved_uat_rehearsal(*uat_run, rehearsal_id)
                    if destination is None:
                        raise RuntimeError("separate synthetic UAT run is not authorized")
                    diary.uat_run = (uat_run[0], destination)
                    log.info("Separately authorized synthetic UAT run enabled")
                else:
                    if not await store.bind_new_uat_run(*uat_run):
                        raise RuntimeError("prior UAT run is not eligible for a separate run")
                    log.info("Separate approved UAT run enabled")
            if bot_username:
                if not await store.ready():
                    raise RuntimeError("Telegram webhook requires a ready database")
                try:
                    await telegram.register_webhook(
                        f"{render_origin}/telegram/webhook",
                        secret,
                        bot_username,
                    )
                except ProviderUnavailable:
                    raise RuntimeError("Telegram webhook could not be verified") from None
                log.info("Telegram webhook verified by Bot API")
            if probe_id:
                try:
                    versions = await verify_schema(runtime_dsn, Path("migrations"))
                    log.info("Release schema digests: PASS (%s)", ",".join(versions))
                except (DatabaseError, OSError, ValueError):
                    log.warning("Release schema digests: FAIL")
                log.info("Gemini smoke model=%s", gemini.model)
                if diary.prompt_dialogue:
                    await run_prompt_render_probe(store, gemini, key, probe_id)
                elif diary.story_review:
                    await run_story_render_probe(store, gemini, key, probe_id)
                else:
                    await run_render_probe(store, gemini, admit, key, probe_id)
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
        editor_token=token if diary.prompt_dialogue else None,
    )


if __name__ == "__main__":
    if sys.argv[1:] not in (["migrate"], ["check-schema"]):
        raise SystemExit("usage: python -m src.main {migrate|check-schema}")
    try:
        if sys.argv[1] == "migrate":
            asyncio.run(migrate(_dsn("DATABASE_MIGRATION_URL"), Path("migrations")))
        else:
            versions = asyncio.run(verify_schema(_dsn("DATABASE_URL"), Path("migrations")))
            print("Verified migration versions and digests:", ",".join(versions))
    except (DatabaseError, OSError, ValueError):
        raise SystemExit(
            "migration failed" if sys.argv[1] == "migrate" else "schema verification failed"
        ) from None
