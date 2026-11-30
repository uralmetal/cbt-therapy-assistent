import json
import logging
import re
from pathlib import Path

import httpx
from pydantic import BaseModel, ValidationError

from src.application.ports import ProviderUnavailable
from src.domain.dialogue import Extraction

PROMPTS = Path(__file__).resolve().parents[1] / "prompts"


class SafetyResult(BaseModel, extra="forbid", strict=True):
    threat: bool | None


class Gemini:
    def __init__(self, http: httpx.AsyncClient, key: str, model: str):
        if not re.fullmatch(r"gemini-[a-zA-Z0-9.-]+", model):
            raise ValueError("invalid Gemini model")
        self.http = http
        self.key = key
        self.model = model
        self.url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        )
        self.extract_prompt = (PROMPTS / "extract.md").read_text(encoding="utf-8")
        self.safety_prompt = (PROMPTS / "safety.md").read_text(encoding="utf-8")

    async def safety(self, text):
        result = await self._generate(self.safety_prompt, {"text": text}, SafetyResult)
        if result.threat is None:
            raise ProviderUnavailable
        return result.threat

    async def extract(self, text, field, situation):
        return await self._generate(
            self.extract_prompt,
            {"text": text, "field": field, "situation": situation},
            Extraction,
        )

    async def _generate(self, prompt, data, schema):
        import asyncio

        try:
            async with asyncio.timeout(15):
                response = await self.http.post(
                    self.url,
                    headers={"x-goog-api-key": self.key},
                    json={
                        "systemInstruction": {"parts": [{"text": prompt}]},
                        "contents": [
                            {
                                "role": "user",
                                "parts": [{"text": json.dumps(data, ensure_ascii=False)}],
                            }
                        ],
                        "generationConfig": {
                            "responseMimeType": "application/json",
                            "responseJsonSchema": schema.model_json_schema(),
                            "maxOutputTokens": 2048,
                        },
                    },
                )
                response.raise_for_status()
                body = response.json()
                (candidate,) = body["candidates"]
                if candidate["finishReason"] != "STOP":
                    raise ProviderUnavailable
                parts = candidate["content"]["parts"]
                answer = "".join(part["text"] for part in parts if not part.get("thought"))
                if not 0 < len(answer) <= 8192:
                    raise ProviderUnavailable
                return schema.model_validate_json(answer)
        except httpx.HTTPStatusError as error:
            logging.getLogger("uvicorn.error").warning(
                "Gemini API rejected model %s with HTTP %s",
                self.model,
                error.response.status_code,
            )
            raise ProviderUnavailable from None
        except (
            httpx.HTTPError,
            TimeoutError,
            KeyError,
            ValueError,
            TypeError,
            AttributeError,
            ValidationError,
        ):
            raise ProviderUnavailable from None


class Telegram:
    def __init__(self, http: httpx.AsyncClient, token: str):
        self.http = http
        self.base = f"https://api.telegram.org/bot{token}"

    async def send(self, subject, text, buttons):
        if len(text.encode("utf-16-le")) // 2 > 4096:
            raise ProviderUnavailable
        result = await self._post(
            "sendMessage",
            {
                "chat_id": subject,
                "text": text,
                "reply_markup": {
                    "inline_keyboard": [
                        [{"text": label, "callback_data": action}] for label, action in buttons
                    ]
                },
            },
        )
        if not isinstance(result, dict) or type(result.get("message_id")) is not int:
            raise ProviderUnavailable
        return result["message_id"]

    async def acknowledge_callback(self, callback_id):
        await self._post("answerCallbackQuery", {"callback_query_id": callback_id})

    async def register_webhook(self, endpoint, secret, expected_username):
        bot = await self._post("getMe", {})
        if not isinstance(bot, dict) or bot.get("username", "").casefold() != expected_username:
            raise ValueError("Telegram token belongs to another bot")

        current = await self._post("getWebhookInfo", {})
        if not isinstance(current, dict) or not isinstance(current.get("url"), str):
            raise ProviderUnavailable
        if current["url"] and current["url"] != endpoint:
            raise ValueError("Telegram webhook points to another service")

        updates = ["message", "callback_query"]
        result = await self._post(
            "setWebhook",
            {
                "url": endpoint,
                "secret_token": secret,
                "allowed_updates": updates,
                "max_connections": 1,
                "drop_pending_updates": False,
            },
        )
        if result is not True:
            raise ProviderUnavailable

        confirmed = await self._post("getWebhookInfo", {})
        if (
            not isinstance(confirmed, dict)
            or confirmed.get("url") != endpoint
            or confirmed.get("max_connections") != 1
            or sorted(confirmed.get("allowed_updates") or []) != sorted(updates)
        ):
            raise ProviderUnavailable

    async def _post(self, method, payload):
        try:
            response = await self.http.post(f"{self.base}/{method}", json=payload)
            response.raise_for_status()
            data = response.json()
            if data.get("ok") is not True:
                raise ProviderUnavailable
            return data["result"]
        except (httpx.HTTPError, ValueError, TypeError, AttributeError, KeyError):
            raise ProviderUnavailable from None
