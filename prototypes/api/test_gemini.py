import unittest
from unittest.mock import patch, Mock

import gemini


def fake_response(text):
    """Создаёт искусственный ответ, похожий на ответ Gemini API."""
    response = Mock()

    response.raise_for_status.return_value = None

    response.json.return_value = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {"text": text}
                    ]
                }
            }
        ]
    }

    return response


class GeminiTests(unittest.TestCase):

    def setUp(self):
        # Перед каждым тестом очищаем историю.
        gemini._history.clear()

        # Подставляем тестовые настройки вместо реальных.
        self.env = patch.dict(
            "os.environ",
            {
                "GEMINI_API_KEY": "test-key",
                "GEMINI_MODEL": "test-model",
            },
        )
        self.env.start()

    def tearDown(self):
        self.env.stop()
        gemini._history.clear()

    def test_successful_reply(self):
        """Проверяем успешный ответ и сохранение истории."""

        with patch("gemini.requests.post") as mock_post:
            mock_post.return_value = fake_response(
                "Расскажите, что произошло."
            )

            answer = gemini.reply(
                1001,
                "На встрече отменили доклад."
            )

        self.assertEqual(
            answer,
            "Расскажите, что произошло."
        )

        self.assertEqual(
            len(gemini._history[1001]),
            2
        )

        print("\nТест 1: успешный ответ — OK")

    def test_two_users_have_separate_histories(self):
        """Проверяем, что история пользователей не смешивается."""

        with patch("gemini.requests.post") as mock_post:
            mock_post.side_effect = [
                fake_response("Ответ первого пользователя."),
                fake_response("Ответ второго пользователя."),
            ]

            gemini.reply(1001, "Сообщение первого.")
            gemini.reply(2002, "Сообщение второго.")

        self.assertIn(1001, gemini._history)
        self.assertIn(2002, gemini._history)

        first_history = gemini._history[1001]
        second_history = gemini._history[2002]

        self.assertNotEqual(
            first_history[0]["parts"][0]["text"],
            second_history[0]["parts"][0]["text"],
        )

        self.assertEqual(
            first_history[0]["parts"][0]["text"],
            "Сообщение первого."
        )

        self.assertEqual(
            second_history[0]["parts"][0]["text"],
            "Сообщение второго."
        )

        print("Тест 2: изоляция пользователей — OK")

    def test_timeout_preserves_history_and_retry_works(self):
        """Проверяем ошибку, сохранение истории и повтор."""

        with patch("gemini.requests.post") as mock_post:

            # Сначала успешный запрос.
            mock_post.return_value = fake_response(
                "Первый ответ."
            )

            gemini.reply(1001, "Первое сообщение.")

            # Запоминаем историю до ошибки.
            history_before_error = list(
                gemini._history[1001]
            )

            # Второй запрос завершается таймаутом.
            mock_post.side_effect = (
                gemini.requests.exceptions.Timeout
            )

            error_answer = gemini.reply(
                1001,
                "Второе сообщение."
            )

            self.assertIn(
                "вовремя",
                error_answer.lower()
            )

            # История после ошибки не должна измениться.
            self.assertEqual(
                gemini._history[1001],
                history_before_error
            )

            # Теперь повторяем запрос успешно.
            mock_post.side_effect = None
            mock_post.return_value = fake_response(
                "Повторный запрос успешен."
            )

            retry_answer = gemini.reply(
                1001,
                "Второе сообщение."
            )

            self.assertEqual(
                retry_answer,
                "Повторный запрос успешен."
            )

            # После успешного повтора должны быть
            # сохранены оба обмена.
            self.assertEqual(
                len(gemini._history[1001]),
                4
            )

        print(
            "Тест 3: таймаут, сохранение истории, повтор — OK"
        )
    def test_empty_response(self):
        """Проверяем пустой ответ Gemini."""

        with patch("gemini.requests.post") as mock_post:
            response = Mock()
            response.raise_for_status.return_value = None

            response.json.return_value = {
                "candidates": []
            }

            mock_post.return_value = response

            answer = gemini.reply(
                3003,
                "Тест пустого ответа."
            )

        self.assertIn(
            "не сформировал",
            answer.lower()
        )

        self.assertNotIn(3003, gemini._history)

        print("Тест 4: пустой ответ — OK")

    def test_http_429(self):
        """Проверяем HTTP-ошибку 429."""

        with patch("gemini.requests.post") as mock_post:
            response = Mock()

            response.raise_for_status.side_effect = (
                gemini.requests.exceptions.HTTPError(
                    "429 Too Many Requests"
                )
            )

            mock_post.return_value = response

            answer = gemini.reply(
                4004,
                "Тест ошибки API."
            )

        self.assertIn(
            "не удалось связаться",
            answer.lower()
        )

        self.assertNotIn(4004, gemini._history)

        print("Тест 5: HTTP 429 — OK")

    def test_alternating_users_keep_separate_context(self):
        """Проверяем чередование сообщений двух пользователей."""

        responses = [
            "Ответ 1 пользователю 1001.",
            "Ответ 1 пользователю 2002.",
            "Ответ 2 пользователю 1001.",
            "Ответ 2 пользователю 2002.",
        ]

        with patch("gemini.requests.post") as mock_post:
            mock_post.side_effect = [
                fake_response(text)
                for text in responses
            ]

            # Чередуем сообщения двух пользователей.
            gemini.reply(1001, "Ситуация пользователя A.")
            gemini.reply(2002, "Ситуация пользователя B.")
            gemini.reply(1001, "Мысли пользователя A.")
            gemini.reply(2002, "Мысли пользователя B.")

            # Смотрим, какие истории отправлялись в API.
            calls = mock_post.call_args_list

        # Запрос третьим по порядку (второе сообщение A)
        # должен содержать историю только пользователя A.
        contents_a = calls[2].kwargs["json"]["contents"]

        texts_a = [
            part["text"]
            for item in contents_a
            for part in item["parts"]
        ]

        self.assertIn("Ситуация пользователя A.", texts_a)
        self.assertIn("Мысли пользователя A.", texts_a)

        self.assertNotIn("Ситуация пользователя B.", texts_a)
        self.assertNotIn("Мысли пользователя B.", texts_a)

        # Запрос четвертый (второе сообщение B)
        # должен содержать историю только пользователя B.
        contents_b = calls[3].kwargs["json"]["contents"]

        texts_b = [
            part["text"]
            for item in contents_b
            for part in item["parts"]
        ]

        self.assertIn("Ситуация пользователя B.", texts_b)
        self.assertIn("Мысли пользователя B.", texts_b)

        self.assertNotIn("Ситуация пользователя A.", texts_b)
        self.assertNotIn("Мысли пользователя A.", texts_b)

        print(
            "Тест 6: чередование пользователей и изоляция контекста — OK"
        )

if __name__ == "__main__":
    unittest.main(verbosity=2)

