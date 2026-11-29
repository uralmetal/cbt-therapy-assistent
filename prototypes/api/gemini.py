def reply(user_id: int, text: str) -> str:
    """Временный ответ для подключения Telegram без Gemini."""
    return "Заглушка Gemini: текст получен."


import os
from pathlib import Path

import requests


API_TIMEOUT = (5, 30)
MAX_TELEGRAM_LENGTH = 4096

API_URL_TEMPLATE = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    "{model}:generateContent"
)

# История успешных диалогов хранится отдельно для каждого пользователя.
_history: dict[int, list[dict]] = {}

PROMPT_PATH = Path(__file__).with_name("prompt.md")

try:
    SYSTEM_PROMPT = PROMPT_PATH.read_text(encoding="utf-8").strip()
    PROMPT_ERROR = None
except OSError:
    SYSTEM_PROMPT = ""
    PROMPT_ERROR = "Не удалось загрузить системный промпт."


def reply(user_id: int, text: str) -> str:
    """Отправляет сообщение в Gemini и возвращает текст ответа."""

    if PROMPT_ERROR:
        return PROMPT_ERROR

    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    model = os.getenv("GEMINI_MODEL", "").strip()

    if not api_key or not model:
        return "Не настроены параметры Gemini API. Обратитесь к разработчику."

    previous_history = _history.get(user_id, [])

    contents = previous_history + [
        {
            "role": "user",
            "parts": [{"text": text}],
        }
    ]

    payload = {
        "systemInstruction": {
            "parts": [{"text": SYSTEM_PROMPT}],
        },
        "contents": contents,
    }

    headers = {
        "x-goog-api-key": api_key,
        "Content-Type": "application/json",
    }

    url = API_URL_TEMPLATE.format(model=model)

    try:
        response = requests.post(
            url,
            headers=headers,
            json=payload,
            timeout=API_TIMEOUT,
        )
        response.raise_for_status()
        data = response.json()

    except requests.exceptions.Timeout:
        return "Gemini не ответил вовремя. Попробуйте отправить сообщение ещё раз."

    except requests.exceptions.RequestException:
        return "Не удалось связаться с Gemini. Попробуйте ещё раз позже."

    except ValueError:
        return "Gemini вернул некорректный ответ. Попробуйте ещё раз."

    try:
        candidates = data["candidates"]
        parts = candidates[0]["content"]["parts"]

        answer = "".join(
            part["text"]
            for part in parts
            if isinstance(part, dict)
            and isinstance(part.get("text"), str)
        ).strip()

    except (KeyError, IndexError, TypeError):
        answer = ""

    if not answer:
        return "Gemini не сформировал текстовый ответ. Попробуйте ещё раз."

    if len(answer) > MAX_TELEGRAM_LENGTH:
        answer = answer[:MAX_TELEGRAM_LENGTH - 1] + "…"

    # История обновляется только после получения корректного ответа.
    _history[user_id] = previous_history + [
        {
            "role": "user",
            "parts": [{"text": text}],
        },
        {
            "role": "model",
            "parts": [{"text": answer}],
        },
    ]

    return answer
