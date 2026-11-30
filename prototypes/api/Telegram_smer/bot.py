import asyncio
import os

from aiogram import Bot, Dispatcher
from aiogram.filters import CommandStart
from aiogram.types import Message

from google import genai
from google.genai import types
from dotenv import load_dotenv

# Загружаем ключи
load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

# Подключаем Telegram
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

# Подключаем ИИ
ai = genai.Client(api_key=GEMINI_API_KEY)


@dp.message(CommandStart())
async def start(message: Message):
    await message.answer(
        "Привет! Я ИИ-бот.\n"
        "Напиши мне что-нибудь, и я отвечу."
    )


@dp.message()
async def chat(message: Message):

       if not message.text:
        await message.answer("Пока я умею работать только с текстом.")
        return

    await message.answer("Думаю...")

    try:
        response = await ai.aio.models.generate_content(
           model="gemini-2.5-flash",
            contents=message.text,
            config=types.GenerateContentConfig(
                system_instruction=(
                    "Ты дружелюбный, умный и внимательный ИИ-помощник. "
                    "Отвечай на русском языке. "
                    "Поддерживай естественный диалог."
                )
            )
        )

        answer = response.text

        if not answer:
            answer = "Не удалось сформировать текстовый ответ."

        await message.answer(answer)

    except Exception as e:
        print(f"Ошибка Gemini: {e}")
        await message.answer(
            "Произошла ошибка при обращении к ИИ."
        )
        print(e)


async def main():
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
    # Gemini integration