import json
import logging
import re
from pathlib import Path
from typing import Annotated, Literal

import httpx
from pydantic import BaseModel, Field, StringConstraints

from src.application.ports import ProviderUnavailable
from src.domain.dialogue import MAX_FIELD, Extraction, SmerField, Span
from src.domain.review import DialogueExtraction, StartIntent, StoryExtraction

LOG = logging.getLogger("uvicorn.error")
PROMPTS = Path(__file__).resolve().parents[1] / "prompts"


class SafetyResult(BaseModel, extra="forbid", strict=True):
    threat: bool | None


class QuotedField(BaseModel, extra="forbid", strict=True):
    field: SmerField
    quote: Annotated[str, StringConstraints(min_length=1, max_length=MAX_FIELD)]


class ExtractionResponse(BaseModel, extra="forbid", strict=True):
    verdict: Literal["clear", "ambiguous", "other_episode"]
    spans: list[QuotedField] = Field(max_length=8)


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
        self.intent_prompt = (PROMPTS / "intent.md").read_text(encoding="utf-8")
        self.story_prompt = (PROMPTS / "story.md").read_text(encoding="utf-8")
        self.dialogue_prompt = (PROMPTS / "conversation.md").read_text(encoding="utf-8")

    async def safety(self, text):
        result = await self._generate(self.safety_prompt, {"text": text}, SafetyResult)
        if result.threat is None:
            raise ProviderUnavailable
        return result.threat

    async def extract(self, text, field, situation):
        result = await self._generate(
            self.extract_prompt,
            {"text": text, "field": field, "situation": situation},
            ExtractionResponse,
        )
        spans = []
        for item in result.spans:
            start = text.find(item.quote)
            if start < 0 or text.find(item.quote, start + 1) >= 0:
                LOG.warning("Gemini extraction rejected: quote source missing or ambiguous")
                raise ProviderUnavailable
            spans.append(
                Span(
                    field=item.field,
                    start=start,
                    end=start + len(item.quote),
                    quote=item.quote,
                )
            )
        return Extraction(verdict=result.verdict, spans=spans)

    async def route_start(self, text):
        return await self._generate(self.intent_prompt, {"text": text}, StartIntent)

    async def extract_story(self, text, field, situation, *, edit):
        return await self._generate(
            self.story_prompt,
            {"text": text, "field": field, "situation": situation, "edit": edit},
            StoryExtraction,
        )

    async def converse(self, text, draft):
        return await self._generate(
            self.story_prompt + "\n\n" + self.dialogue_prompt,
            {
                "text": text,
                "field": draft.dialogue_field,
                "fields": draft.fields,
                "skipped": sorted(draft.skipped),
                "observations": draft.observations,
                "history": [turn.model_dump() for turn in draft.dialogue[-6:]],
            },
            DialogueExtraction,
        )

    async def _generate(self, prompt, data, schema):
        import asyncio

        try:
            async with asyncio.timeout(15):
                response = await self.http.post(
                    self.url,
                    headers={"x-goog-api-key": self.key},
                    timeout=httpx.Timeout(12, connect=4),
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
            LOG.warning(
                "Gemini API rejected model %s with HTTP %s",
                self.model,
                error.response.status_code,
            )
            raise ProviderUnavailable from None
        except (httpx.TimeoutException, TimeoutError):
            LOG.warning("Gemini %s timed out", schema.__name__)
            raise ProviderUnavailable from None
        except (httpx.HTTPError, KeyError, ValueError, TypeError, AttributeError):
            LOG.warning("Gemini %s returned no usable response", schema.__name__)
            raise ProviderUnavailable from None


class Telegram:
    def __init__(self, http: httpx.AsyncClient, token: str, *, editor_origin=""):
        self.http = http
        self.editor_origin = editor_origin
        self.base = f"https://api.telegram.org/bot{token}"

    def _button(self, label, action):
        if self.editor_origin and action.startswith("webapp:"):
            token = action.removeprefix("webapp:")
            return {"text": label, "web_app": {"url": f"{self.editor_origin}/editor?v={token}"}}
        return {"text": label, "callback_data": action}

    async def send(self, subject, text, buttons):
        if len(text.encode("utf-16-le")) // 2 > 4096:
            raise ProviderUnavailable
        result = await self._post(
            "sendMessage",
            {
                "chat_id": subject,
                "text": text,
                "reply_markup": {
                    "inline_keyboard": [[self._button(label, action)] for label, action in buttons]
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
