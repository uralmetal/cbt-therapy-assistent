# Эксплуатация и выпуск Functional MVP

## Окружения и ветки

| Назначение | Источник приложения и Blueprint | Ресурсы |
| --- | --- | --- |
| Ревью Functional MVP | `feature/functional-mvp`, [render.yaml](../../render.yaml) | Существующий [сервис Render](https://dashboard.render.com/web/srv-dc6n245g1s2s73d45hjg), отдельный [проект Supabase](https://supabase.com/dashboard/project/wiyhewtjwhmttpeqmgwk), `@CBT_therapy_assistent_bot` |
| Production | защищённая `main`, [render.production.yaml](../../render.production.yaml) | Новый сервис `cbt-therapy-assistent-production` в проекте **CBT Therapy Assistent → Production** с собственным Telegram-ботом, Supabase и проектом Gemini |

Оба сервиса привязаны к своим веткам, выкладка приложения запускается вручную. При подключении нового Blueprint убедитесь, что выключены автосинхронизация Blueprint и PR previews. `autoDeployTrigger: "off"` отключает автоматическую выкладку кода. Синхронизация шаблона управляется отдельно. У production сейчас подготовлен шаблон, создание ресурсов выполняется в ходе первого выпуска. [Blueprints Render](https://render.com/docs/infrastructure-as-code#setup) · [Выкладка Render](https://render.com/docs/deploys).

## Подготовка первого production-окружения

1. Создайте выделенного бота через [BotFather](https://t.me/BotFather), отдельный проект Supabase и отдельный проект/ключ Gemini. Согласуйте список допущенных аккаунтов, профиль синтетических данных и доступность модели на выбранном тарифе. Исходящие запросы к Gemini ограничены по проекту и модели. [Квоты Gemini](https://ai.google.dev/gemini-api/docs/rate-limits).
2. В production Supabase создайте роль `cbt_runtime` с LOGIN без административных прав. Задайте пароль через защищённую сессию `psql` командой `\password cbt_runtime`. Используйте отдельную строку соединения мигратора. При отсутствии direct IPv6 подходит Session Pooler. Обе строки соединения используют `sslmode=verify-full` и доверенный корневой сертификат проекта. [Подключение Supabase](https://supabase.com/docs/guides/database/connecting-to-postgres).
3. Из проверяемой версии примените миграции `0001`–`0004` через `uv run --locked python -m src.main migrate`. Значение `DATABASE_MIGRATION_URL` существует только в защищённом окружении оператора. Параметры роли из миграций проверяются при наличии `cbt_runtime` в момент установки. Оператор выдаёт дополнительно нужные права на базовые таблицы:

   ```sql
   GRANT USAGE ON SCHEMA cbt TO cbt_runtime;
   GRANT SELECT ON cbt.schema_migration, cbt.uat_rehearsal_authorization TO cbt_runtime;
   GRANT SELECT, INSERT, UPDATE ON cbt.subject, cbt.save_attempt TO cbt_runtime;
   GRANT SELECT, INSERT ON cbt.inbox, cbt.card TO cbt_runtime;
   GRANT SELECT, INSERT, UPDATE, DELETE ON cbt.call_budget TO cbt_runtime;
   ```

   Для Session Pooler используется имя `cbt_runtime.<project-ref>`. URI-пароль кодируется для URI. Для цепочки Supabase Root 2021 в репозитории есть публичный сертификат `src/infrastructure/supabase-prod-ca-2021.crt`. Проверьте соответствие сертификата именно production endpoint.
4. После появления проверенного релизного коммита в `main` подключите отдельный Render Blueprint с Branch `main` и Blueprint Path `render.production.yaml`. Проверьте план. Он должен добавлять только новый сервис в Production и содержать только имена параметров, перечисленные ниже. Проверьте, что целевые ресурсы и значения принадлежат production перед применением плана.

## Параметры

Значения секретов вносятся напрямую в Render Environment. Полный список ключей находится в [шаблоне](../../.env.example).

| Ключ | Назначение |
| --- | --- |
| `CBT_PROMPT_DIALOGUE`, `CBT_SYNTHETIC_FREE_TEXT_REVIEW` | `1` для актуального закрытого профиля. `CBT_PROMPT_DIALOGUE` также включает Router. |
| `APPROVED_PROFILE_ID`, `APPROVED_TEXT_SHA256` | Согласованный ID профиля и через запятую SHA-256 синтетических реплик. Хеши нужны для запуска, точный список используется профилем точных реплик и историческими повторами. |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_BOT_USERNAME` | Токен и имя выделенного бота. Render предоставляет `RENDER_EXTERNAL_URL`. При старте приложение сверяет имя и регистрацию webhook с Bot API. |
| `TELEGRAM_ALLOWED_USER_IDS` | Числовые ID допущенных личных аккаунтов через запятую, до десяти. |
| `TELEGRAM_WEBHOOK_SECRET`, `INBOX_HMAC_KEY` | Два независимых секрета. Подходит отдельный результат `openssl rand -hex 32` для каждого. HMAC-ключ задаёт псевдонимы, его сохраняют между перезапусками одного окружения. |
| `DATABASE_URL` | Строка ограниченной роли приложения с проверяемым TLS. |
| `GEMINI_API_KEY`, `GEMINI_MODEL` | Ключ отдельного проекта и разрешённый model ID. На стенде подтверждён `gemini-3.5-flash-lite`. |
| `GEMINI_CALLS_PER_MINUTE`, `GEMINI_CALLS_PER_DAY` | Внутренние бюджеты в пределах квот проекта. Требование `0 < RPM <= RPD <= 10000`. |

Команда для генерации строки фикстур из корня репозитория.

```bash
python3 - <<'PY'
from hashlib import sha256
from pathlib import Path

messages = Path("docs/product/uat-fixtures.txt").read_text(encoding="utf-8").splitlines()
print(",".join(sha256(message.encode("utf-8")).hexdigest() for message in messages if message))
PY
```

Привязки `CBT_UAT_NEW_RUN_SUBJECT`, `CBT_UAT_NEW_RUN_ID` и `CBT_UAT_REHEARSAL_ID` относятся к отдельным согласованным историческим прогонам и не входят в конфигурацию production. Операторские шаги для них зафиксированы в [истории инструкции](https://github.com/uralmetal/cbt-therapy-assistent/blob/ec1882d510f68889ca9bc961212731a1549cd348/docs/technical/mvp-operations.md#отдельный-повторный-uat-для-одного-аккаунта).

## Проверка и выкатка

1. Убедитесь, что в PR зелёный job **Functional MVP tests**. Проверьте стенд и обсудите новый контур перед объединением PR в `main`. После merge зафиксируйте фактический SHA `main` и дождитесь проверки этого коммита. Release-проверки описаны в [Git workflow](git-workflow.md).
2. Убедитесь, что нужная версия схемы применена в production, а сервис привязан к `main`. Первый запуск выполняет Blueprint. Для дальнейших выпусков в production выберите **Deploy specific commit** с проверенным SHA из `main`.
3. Проверьте версии и SHA-256 миграций командой `uv run --locked python -m src.main check-schema` с ограниченной `DATABASE_URL`. Целевой набор — 0001–0004. HTTP 200 отражает совместимость работы схемы. Сверьте SHA в Render Deploys, состояние `Live`, HTTP 200 от `/healthz` и строку `Telegram webhook verified by Bot API`. Сверьте, что боты ревью и production указывают на свои URL. Приложение прекращает запуск, если токен относится к другому боту или тот уже направляет обновления на другой URL.
4. С отдельного допущенного production-аккаунта пройдите сокращённый [UAT](../product/uat-functional-mvp.md). Проверьте первый вход и примеры, создание черновика с Gemini, возврат из частичного итога, клиентский редактор, Save и повторный `/start`. Выберите вымышленные реплики. Сохраните краткий результат без персональных данных.
5. Если нужно подтвердить Gemini и PostgreSQL без Telegram-сообщений, настройте уникальный `CBT_RENDER_PROBE_ID` для запуска отдельной инструментальной пробы. Она использует два виртуальных субъекта и реальный Gemini. В логах `Prompt release smoke` видны обычная обработка, восстановление, редактор, safety, Save, онбординг и изоляция. Повторный запуск приложения с тем же ID проверяет сохранённый Save и черновик в строке `Prompt release restart` без повторных вызовов Gemini. Зафиксируйте результаты по проверяемому SHA. Это дополнительная проверка, отдельно от клиентского smoke.

## Сбои и откат

- Недоступность контейнера или PostgreSQL диагностируется по `/healthz`, версии миграции и логам старта. Бот может показать сохранённый вопрос через `/start`. Обычная ошибка Gemini предлагает повтор или отказ от принятой реплики, а отказ проверки безопасности пропускает отдельную реплику.
- Неопределённый Save сверяется адресной кнопкой «Проверить запись». «Статус» и `/status` показывают имеющийся результат. Пока актуальная попытка обрабатывается, адресная проверка также возвращает ожидание. Устаревший токен редактора или кнопки требует нового показа.
- Откат приложения выполняйте к предыдущему production SHA с совместимой схемой. Повторите проверку webhook, состояния и карточки. Откат сборки не восстанавливает БД. Синтетические карточки хранятся без установленного срока. Отдельные резервные копии на текущем этапе не настроены как обязательные.

## Локальная проверка

```bash
uv sync --locked
uv run --locked ruff check src tests
uv run --locked ruff format --check src tests
./scripts/check-prototype.sh
LOCAL_TEST_POSTGRES_DSN='host=/path/to/local/socket dbname=postgres' uv run --locked pytest -q
```

Интеграционные тесты создают и удаляют временные базы на локальном Unix socket. Telegram и Gemini подменяются тестовыми адаптерами.
