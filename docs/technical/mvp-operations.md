# Запуск и эксплуатация Functional MVP

## Изолированный запуск

`uv sync --locked` устанавливает зафиксированные зависимости. `uv run --locked python -m pytest -q` исполняет сценарии с подменой Telegram и Gemini. Интеграционный набор запускается с `LOCAL_TEST_POSTGRES_DSN`, указывающим на локальный Unix socket экземпляра PostgreSQL с разрешением создавать временные базы.

```bash
uv run --locked ruff check src tests
uv run --locked ruff format --check src tests
./scripts/check-prototype.sh
```

Для проверки входа без исторического проекта скопируйте только `src/`, `migrations/`, `tests/`, `pyproject.toml` и `uv.lock` в пустой каталог, установите зависимости и повторите тесты.

## Один стенд в Render

Целевой workspace — Vyacheslav's workspace. Blueprint содержит проект **CBT Therapy Assistent** и одно окружение **Functional MVP**. На время приёмки отключены автообновления. После допуска оператора миграций и согласования плана стенд разворачивается на конкретном SHA ветки `feature/functional-mvp`. Сверьте commit в истории Deploys, SHA PR и `/healthz`. Запишите время развёртывания, версию миграции и идентификатор сервиса в отчёт поставки. После принятия и merge тот же сервис можно перевести на `main`. [Развёртывание на Render](https://render.com/docs/deploys)

1. В выделенном проекте Supabase примените миграцию командой `uv run --locked python -m src.main migrate`, задав `DATABASE_MIGRATION_URL` в защищённом окружении оператора. Используйте нативное подключение PostgreSQL или Session Pooler, если среда не поддерживает адрес direct IPv6. Используйте `sslmode=verify-full` с доверенным корневым сертификатом. [Варианты подключения Supabase](https://supabase.com/docs/guides/database/connecting-to-postgres)
2. Создайте отдельную роль входа для приложения штатными средствами Supabase. Передайте приложению только `USAGE ON SCHEMA cbt`, `SELECT ON cbt.schema_migration`, `SELECT, INSERT, UPDATE ON cbt.subject`, `SELECT, INSERT ON cbt.inbox, cbt.card` и `SELECT, INSERT, UPDATE, DELETE ON cbt.call_budget`. У роли приложения нет прав менять схему или удалять карточки. Задайте пароль через защищённый менеджер и поместите строку этой роли в `DATABASE_URL` сервиса.
3. Создайте выделенного бота через [BotFather](https://t.me/BotFather) командой `/newbot`. Запишите username для UAT. В Render откройте страницу сервиса, раздел **Environment**, и задайте `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_USER_IDS`, `TELEGRAM_WEBHOOK_SECRET` и `INBOX_HMAC_KEY`. Секрет webhook генерируется отдельно как минимум 32 символами из букв ASCII, цифр, `_` и `-`. Ключ inbox — 32 случайных байта в hex, например вывод `openssl rand -hex 32` в защищённом терминале. Сохраняйте его в течение жизни записей дедупликации. [Telegram Bot API](https://core.telegram.org/bots/api#setwebhook)
4. Там же установите `GEMINI_API_KEY`, утверждённый `GEMINI_MODEL`, `GEMINI_CALLS_PER_MINUTE` и `GEMINI_CALLS_PER_DAY` в пределах фактических квот проекта. Назначьте идентификатор согласованного допуска `APPROVED_PROFILE_ID`. Для `APPROVED_TEXT_SHA256` вычислите SHA-256 строк UAT в UTF-8 без завершающего перевода строки, объедините значения запятыми. В список включите согласованные команды `/start`, `/status` и `/help`, которые будут использоваться. Настройка хешей не заменяет утверждение состава участников и текстов. [Квоты Gemini](https://aistudio.google.com/docs/rate-limits)
5. Выполните ручной Deploy specific commit. После 200 от `/healthz` проверьте выделенного бота через `getMe` и `getWebhookInfo`. Зарегистрируйте `setWebhook` с URL `https://<service>/telegram/webhook`, установленным `secret_token`, `max_connections=1` и `allowed_updates=["message","callback_query"]`. Не включайте уничтожение ожидающих обновлений. Следуйте явным результатам Bot API. [Методы Telegram](https://core.telegram.org/bots/api#getwebhookinfo)

Проверяйте webhook через клиент, читающий токен из защищённого окружения, без передачи токена аргументом командной строки и без печати URL API. В репозиторий попадают только имена переменных из [шаблона](../../.env.example). Пользовательские маршруты запускаются после готовности среды и допуска участников.

## Сбои и откат

- `/healthz` проверяет доступность БД и версию схемы. Проверки Telegram и Gemini выполняются отдельными сценариями выбранной версии. Просматривайте только обезличенные логи и счётчики. Отключён access log Uvicorn.
- При холодном старте проверьте HTTP-готовность и статус webhook, включая число ожидающих обновлений. Для неизвестного результата сохранения используйте «Проверить запись» или согласованную команду `/status`. Старые кнопки не подтверждают новый показ.
- Для отката приложения выберите предыдущий проверенный commit, совместимый с фактической версией миграции, и выполните повторный webhook smoke-test. Не удаляйте данные ради отката. При несовместимости сначала остановите закрытый прогон, согласуйте восстановление только на изолированном Supabase и зафиксируйте версию схемы, состояние сохранений, правила удаления и сохранение блокировок.
- Порядок удаления и резервного копирования подтверждается по Q09. До живого прогона нужно иметь проверяемую процедуру очистки и документированные ограничения резервных копий. Удаление текста не может разблокировать Halted или нерешённый вход.
