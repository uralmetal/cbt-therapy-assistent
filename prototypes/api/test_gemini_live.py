import os
from gemini import reply


def main():
    print("Проверка настроек:")

    api_key = os.getenv("GEMINI_API_KEY", "")
    model = os.getenv("GEMINI_MODEL", "")

    print("API-ключ задан:", bool(api_key))
    print("Модель:", model if model else "НЕ ЗАДАНА")

    print("\nОтправляем запрос Gemini...")

    answer = reply(
        user_id=1001,
        text="Привет. Хочу начать новую СМЭР-карточку."
    )

    print("\nОтвет Gemini:")
    print(answer)

if __name__ == "__main__":
    main()
