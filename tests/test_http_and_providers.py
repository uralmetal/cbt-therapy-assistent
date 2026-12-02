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
                    {"field": "Э", "quote": "Досада"},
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
        span = (await gemini.extract("Я: Досада", "Э", "Ситуация")).spans[0]
        assert (span.start, span.end, span.quote) == (3, 9, "Досада")
        for source in ("Тревога", "Досада. Досада."):
            with pytest.raises(ProviderUnavailable):
                await gemini.extract(source, "Э", "Ситуация")
    a, b, *_ = payloads
    assert a["systemInstruction"] != b["systemInstruction"]
    assert set(json.loads(a["contents"][0]["parts"][0]["text"])) == {"text"}
    assert set(json.loads(b["contents"][0]["parts"][0]["text"])) == {"text", "field", "situation"}
    assert "responseJsonSchema" in a["generationConfig"]


async def test_gemini_story_requires_explicit_quote_context():
    value = {
        "field": "Э",
        "quote": "досаду",
        "context_quote": "Я почувствовал досаду.",
        "owner": "self",
        "assertion": "asserted",
    }

    def provider(request):
        body = {"other_episode": False, "values": [value], "clarification": None}
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(body)}]}}
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as http:
        gemini = Gemini(http, "test-local-fixture", "gemini-fixture")
        result = await gemini.extract_story("Я почувствовал досаду.", "Э", None, edit=False)
        assert result.values[0].context_quote == "Я почувствовал досаду."
        value.pop("context_quote")
        with pytest.raises(ProviderUnavailable):
            await gemini.extract_story("Я почувствовал досаду.", "Э", None, edit=False)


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


@pytest.mark.parametrize("current", ["", "https://another.example/webhook"])
async def test_register_webhook_preserves_queue_and_does_not_move_existing_webhook(current):
    target = "https://test.onrender.com/telegram/webhook"
    methods = []

    def provider(request):
        method = request.url.path.rsplit("/", 1)[-1]
        methods.append(method)
        if method == "getMe":
            result = {"username": "CBT_therapy_assistent_bot"}
        elif method == "getWebhookInfo":
            result = {
                "url": target if "setWebhook" in methods else current,
                "allowed_updates": ["callback_query", "message"],
                "max_connections": 1,
            }
        else:
            assert method == "setWebhook"
            assert json.loads(request.content) == {
                "url": target,
                "secret_token": "fixture-secret",
                "allowed_updates": ["message", "callback_query"],
                "max_connections": 1,
                "drop_pending_updates": False,
            }
            result = True
        return httpx.Response(200, json={"ok": True, "result": result})

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as http:
        telegram = Telegram(http, "123:fixture")
        if current:
            with pytest.raises(ValueError, match="another service"):
                await telegram.register_webhook(
                    target, "fixture-secret", "cbt_therapy_assistent_bot"
                )
            assert methods == ["getMe", "getWebhookInfo"]
        else:
            await telegram.register_webhook(target, "fixture-secret", "cbt_therapy_assistent_bot")
            assert methods == ["getMe", "getWebhookInfo", "setWebhook", "getWebhookInfo"]


def test_render_startup_refuses_wrong_telegram_bot(monkeypatch):
    from fastapi.testclient import TestClient

    from src import main

    class ReadyStore:
        def __init__(self, *args):
            pass

        async def open(self):
            pass

        async def ready(self):
            return True

        async def close(self):
            pass

    async def wrong_bot(*args):
        raise ValueError("Telegram token belongs to another bot")

    monkeypatch.setattr(main, "PostgresStore", ReadyStore)
    monkeypatch.setattr(Telegram, "register_webhook", wrong_bot)
    for name, value in {
        "APPROVED_PROFILE_ID": "fixture",
        "APPROVED_TEXT_SHA256": "a" * 64,
        "TELEGRAM_WEBHOOK_SECRET": "z" * 32,
        "TELEGRAM_ALLOWED_USER_IDS": "1",
        "GEMINI_CALLS_PER_MINUTE": "5",
        "GEMINI_CALLS_PER_DAY": "30",
        "TELEGRAM_BOT_TOKEN": "123:fixture",
        "INBOX_HMAC_KEY": "b" * 64,
        "TELEGRAM_WEBHOOK_BOT_USERNAME": "fixture_bot",
        "RENDER_EXTERNAL_URL": "https://test.onrender.com",
        "DATABASE_URL": "postgresql://fixture@db.test/postgres?sslmode=verify-full",
        "GEMINI_API_KEY": "fixture",
        "GEMINI_MODEL": "gemini-fixture",
    }.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match="another bot"), TestClient(main.app_factory()):
        pytest.fail("a mismatched bot must not start")
