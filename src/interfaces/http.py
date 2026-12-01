import json
import logging
from secrets import compare_digest

from fastapi import FastAPI, Request, Response

from src.application.ports import ProviderUnavailable, StorageUnavailable
from src.domain.events import parse_update
from src.interfaces.editor import install_editor

LOG = logging.getLogger("cbt")
HEADER = "X-Telegram-Bot-Api-Secret-Token"
MAX_UPDATE = 32_768


def create_app(diary, *, secret, allowed, ready, callback_ack, lifespan=None, editor_token=None):
    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/healthz")
    async def health():
        return Response(status_code=200 if await ready() else 503)

    @app.post("/telegram/webhook")
    async def webhook(request: Request):
        supplied = request.headers.get(HEADER, "")
        if not supplied.isascii() or not compare_digest(supplied, secret):
            return Response(status_code=403)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_UPDATE:
                return Response(status_code=413)
            body.extend(chunk)
        try:
            raw = json.loads(body)
        except (ValueError, RecursionError):
            return Response(status_code=400)
        event = parse_update(raw, allowed)
        if event is None:
            return Response(status_code=200)
        try:
            await diary.handle(event)
        except StorageUnavailable:
            LOG.warning("storage unavailable")
            try:
                await diary.report_storage_unavailable(event)
            except ProviderUnavailable:
                LOG.warning("chat delivery unavailable")
            return Response(status_code=503)
        except ProviderUnavailable:
            LOG.warning("chat delivery unavailable")
        if event.callback_id:
            try:
                await callback_ack(event.callback_id)
            except ProviderUnavailable:
                LOG.warning("callback acknowledgement unavailable")
        return Response(status_code=200)

    if editor_token:
        install_editor(app, diary, bot_token=editor_token, allowed=allowed)
    return app
