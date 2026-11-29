
from gemini import reply


def main():
    user_id = 1001

    print("=" * 50)
    print("Интерактивный тест СМЭР-ассистента")
    print("Напиши сообщение и нажми Enter.")
    print("Для завершения введи: выход")
    print("=" * 50)

    # Начинаем новый диалог.
    answer = reply(
        user_id=user_id,
        text="Привет. Хочу начать новую СМЭР-карточку."
    )

    print("\nСМЭР-ассистент:", answer)

    # Продолжаем диалог.
    while True:
        try:
            user_text = input("\nТы: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nДиалог завершён.")
            break

        if not user_text:
            continue

        if user_text.lower() == "выход":
            print("Диалог завершён.")
            break

        answer = reply(
            user_id=user_id,
            text=user_text
        )

        print("\nСМЭР-ассистент:", answer)


if __name__ == "__main__":
    main()
