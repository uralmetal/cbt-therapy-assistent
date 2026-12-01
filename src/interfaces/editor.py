import hmac
import json
import re
import time
from pathlib import Path
from urllib.parse import parse_qsl

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from src.application.ports import StorageUnavailable
from src.domain.dialogue import SmerField

ASSETS = Path(__file__).with_name("editor_assets")
HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}
TOKEN = re.compile(r"[A-Za-z0-9_-]{20,40}")
MAX_BODY = 24_576


class EditorUpdate(BaseModel, strict=True, extra="forbid"):
    fields: dict[SmerField, str]


def telegram_editor_user(init_data, signing_key, allowed, now):
    if not init_data or len(init_data) > 8192:
        return None
    try:
        pairs = parse_qsl(init_data, strict_parsing=True, max_num_fields=24, errors="strict")
        data = dict(pairs)
        if len(pairs) != len(data):
            return None
        received = data.pop("hash")
        if not re.fullmatch(r"[a-f0-9]{64}", received):
            return None
        signed = "\n".join(f"{key}={value}" for key, value in sorted(data.items()))
        expected = hmac.digest(signing_key, signed.encode(), "sha256").hex()
        if not hmac.compare_digest(received, expected):
            return None
        age = now - int(data["auth_date"])
        user = json.loads(data["user"])
        if not isinstance(user, dict):
            return None
        identifier = user.get("id")
        if not -30 <= age <= 1800 or type(identifier) is not int or identifier not in allowed:
            return None
        return identifier
    except (ValueError, KeyError, RecursionError):
        return None


def install_editor(app: FastAPI, diary, *, bot_token, allowed):
    signing_key = hmac.digest(b"WebAppData", bot_token.encode(), "sha256")

    def get_user(request):
        return telegram_editor_user(
            request.headers.get("X-Telegram-Init-Data", ""), signing_key, allowed, time.time()
        )

    @app.get("/editor")
    async def editor():
        return FileResponse(
            ASSETS / "index.html",
            headers={
                **HEADERS,
                "Content-Security-Policy": (
                    "default-src 'none'; script-src 'self' https://telegram.org; "
                    "style-src 'self' 'unsafe-inline'; connect-src 'self'; base-uri 'none'"
                ),
            },
        )

    @app.get("/editor/app.js")
    async def editor_script():
        return FileResponse(ASSETS / "app.js", media_type="text/javascript", headers=HEADERS)

    @app.get("/editor/draft")
    async def get_draft(request: Request, version: str):
        user = get_user(request)
        if user is None:
            return Response(status_code=403, headers=HEADERS)
        if not TOKEN.fullmatch(version):
            return Response(status_code=409, headers=HEADERS)
        try:
            fields = await diary.editor_snapshot(user, version)
        except StorageUnavailable:
            return Response(status_code=503, headers=HEADERS)
        if fields is None:
            return Response(status_code=409, headers=HEADERS)
        return JSONResponse({"fields": fields}, headers=HEADERS)

    @app.post("/editor/draft")
    async def update_draft(request: Request, version: str):
        user = get_user(request)
        if user is None:
            return Response(status_code=403, headers=HEADERS)
        if not TOKEN.fullmatch(version):
            return Response(status_code=409, headers=HEADERS)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_BODY:
                return Response(status_code=413, headers=HEADERS)
            body.extend(chunk)
        try:
            patch = EditorUpdate.model_validate_json(body)
            applied = await diary.apply_editor(user, version, patch.fields)
        except ValueError:
            return Response(status_code=422, headers=HEADERS)
        except StorageUnavailable:
            return Response(status_code=503, headers=HEADERS)
        if applied is False:
            return Response(status_code=409, headers=HEADERS)
        return JSONResponse({"updated": True, "delivered": applied is True}, headers=HEADERS)
