import json

import httpx
import pytest

from src.application.ports import ProviderUnavailable
from src.infrastructure.providers import Gemini, Telegram
from src.interfaces.http import create_app

SECRET = "test-webhook-secret"
HEADER = {"X-Telegram-Bot-Api-Secret-Token": SECRET}


def update(user=1, chat_type="private"):
    return {
        "update_id": 140,
        "message": {
            "message_id": 141,
            "from": {"id": user, "is_bot": False},
            "chat": {"id": user, "type": chat_type},
            "text": "Начать запись",
        },
    }


async def test_webhook_auth_scope_registration_and_ack(session):
    async def ready():
        return not session.store.fail

    async def callback_ack(callback):
        assert callback == "fixture_cb"

    app = create_app(
        session.diary,
        secret=SECRET,
        allowed=frozenset({1}),
        ready=ready,
        callback_ack=callback_ack,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as http:
        endpoint = "/telegram/webhook"
        assert (await http.post(endpoint, json=update())).status_code == 403
        assert (await http.post(endpoint, headers=HEADER, json=update(2))).status_code == 200
        assert (
            await http.post(endpoint, headers=HEADER, json=update(1, "group"))
        ).status_code == 200
        assert (await http.post(endpoint, headers=HEADER, content=b"{")).status_code == 400
        assert (await http.post(endpoint, headers=HEADER, content=b"x" * 33_000)).status_code == 413
        assert not session.model.safety_seen
        session.store.fail = True
        assert (await http.post(endpoint, headers=HEADER, json=update())).status_code == 503
        assert (await http.get("/healthz")).status_code == 503
        session.store.fail = False
        assert (await http.post(endpoint, headers=HEADER, json=update())).status_code == 200
        assert (await http.post(endpoint, headers=HEADER, json=update())).status_code == 200
        assert session.model.safety_seen == ["Начать запись"]
        assert (await http.get("/healthz")).status_code == 200


async def test_gemini_uses_separate_prompts_and_minimal_data():
    payloads = []

    def provider(request):
        assert request.headers["x-goog-api-key"] == "test-local-fixture"
        assert "test-local-fixture" not in str(request.url)
        body = json.loads(request.content)
        payloads.append(body)
        result = (
            {"threat": False}
            if len(payloads) == 1
            else {
                "verdict": "clear",
                "spans": [
                    {"field": "Э", "start": 0, "end": 6, "quote": "Досада"},
                ],
            }
        )
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {"parts": [{"text": json.dumps(result)}]},
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as http:
        gemini = Gemini(http, "test-local-fixture", "gemini-fixture")
        assert await gemini.safety("Досада") is False
        assert (await gemini.extract("Досада", "Э", "Ситуация")).spans[0].quote == "Досада"
    a, b = payloads
    assert a["systemInstruction"] != b["systemInstruction"]
    assert set(json.loads(a["contents"][0]["parts"][0]["text"])) == {"text"}
    assert set(json.loads(b["contents"][0]["parts"][0]["text"])) == {"text", "field", "situation"}
    assert "responseJsonSchema" in a["generationConfig"]


@pytest.mark.parametrize(
    "result",
    [None, [], {"threat": "false"}, {"threat": False, "saved": True}, {"threat": None}],
)
async def test_invalid_or_unknown_safety_verdict(result):
    def provider(_):
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {"parts": [{"text": json.dumps(result)}]},
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as http:
        with pytest.raises(ProviderUnavailable):
            await Gemini(http, "fixture", "gemini-fixture").safety("Синтетический пример")


async def test_telegram_delivery_error_does_not_echo_request():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(429)),
    ) as http:
        telegram = Telegram(http, "123:fixture-not-secret")
        with pytest.raises(ProviderUnavailable) as error:
            await telegram.send(1, "Вымышленный текст", [("Действие", "example")])
        assert "fixture" not in str(error.value)
        assert "Вымышленный текст" not in str(error.value)
