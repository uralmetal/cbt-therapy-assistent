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
2. Создайте отдельную роль входа для приложения штатными средствами Supabase. Передайте приложению только `USAGE ON SCHEMA cbt`, `SELECT ON cbt.schema_migration`, `SELECT, INSERT, UPDATE ON cbt.subject`, `SELECT, INSERT ON cbt.inbox, cbt.card`, `SELECT, INSERT, UPDATE ON cbt.save_attempt` и `SELECT, INSERT, UPDATE, DELETE ON cbt.call_budget`. У роли приложения нет прав менять схему или удалять карточки. Задайте пароль через защищённый менеджер и поместите строку этой роли в `DATABASE_URL` сервиса.
3. Создайте выделенного бота через [BotFather](https://t.me/BotFather) командой `/newbot`. Запишите username для UAT. В Render откройте страницу сервиса, раздел **Environment**, и задайте `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_USER_IDS`, `TELEGRAM_WEBHOOK_SECRET` и `INBOX_HMAC_KEY`. Секрет webhook генерируется отдельно как минимум 32 символами из букв ASCII, цифр, `_` и `-`. Ключ inbox — 32 случайных байта в hex, например вывод `openssl rand -hex 32` в защищённом терминале. Этот ключ также определяет стабильные псевдонимы в PostgreSQL. Сохраняйте его между выкладками и рестартами. [Telegram Bot API](https://core.telegram.org/bots/api#setwebhook)
4. Там же установите `GEMINI_API_KEY`, утверждённый `GEMINI_MODEL`, `GEMINI_CALLS_PER_MINUTE` и `GEMINI_CALLS_PER_DAY` в пределах фактических квот проекта. Назначьте идентификатор согласованного допуска `APPROVED_PROFILE_ID`. Для `APPROVED_TEXT_SHA256` вычислите SHA-256 строк UAT в UTF-8 без завершающего перевода строки, объедините значения запятыми. В список включите согласованные команды `/start`, `/status` и `/help`, которые будут использоваться. Настройка хешей не заменяет утверждение состава участников и текстов. [Квоты Gemini](https://aistudio.google.com/docs/rate-limits)
5. Выполните ручной Deploy specific commit. На Render приложение регистрирует webhook при запуске с `TELEGRAM_WEBHOOK_BOT_USERNAME`. В Deploy Logs дождитесь `Telegram webhook verified by Bot API`, затем проверьте `/healthz`. При ручной настройке используйте [регистрацию webhook](#регистрация-webhook).

Проверяйте webhook через клиент, читающий токен из защищённого окружения, без передачи токена аргументом командной строки и без печати URL API. В репозиторий попадают только имена переменных из [шаблона](../../.env.example). Пользовательские маршруты запускаются после готовности среды и допуска участников.

## Сбои и откат

- `/healthz` проверяет доступность БД и версию схемы. Проверки Telegram и Gemini выполняются отдельными сценариями выбранной версии. Просматривайте только обезличенные логи и счётчики. Отключён access log Uvicorn.
- При холодном старте проверьте HTTP-готовность и статус webhook, включая число ожидающих обновлений. Для неизвестного результата сохранения используйте «Проверить запись» или согласованную команду `/status`. Старые кнопки не подтверждают новый показ.
- Для отката приложения выберите предыдущий проверенный commit, совместимый с фактической версией миграции, и выполните повторный webhook smoke-test. Не удаляйте данные ради отката. При несовместимости сначала остановите закрытый прогон, согласуйте восстановление только на изолированном Supabase и зафиксируйте версию схемы, состояние сохранений, правила удаления и сохранение блокировок.
- По решению заказчика синтетические карточки хранятся без заданного срока, после прогона обязательного удаления нет. Резервные копии на этом этапе отдельно не настраиваются. Не обещайте восстановление из резервной копии на Free без проверки возможностей провайдера. Разрешённые обработанные реплики удаляются из рабочего набора. При действующем режиме уведомления отдельно пропускаются реплики вне набора, с угрозой или с недоступной проверкой. Исторические блокировки сохраняются в прежних прогонах. Удаление текста не может разблокировать Halted или нерешённый вход.

## Значения в форме первого применения

Откройте ссылку на актуальный Render-план из [Delivery Report](delivery-report.md). В форме применения найдите переменные сервиса внутри **CBT Therapy Assistent → Functional MVP**. Для уже созданного сервиса используйте его вкладку **Environment**. Вводите значения в Render Dashboard.

| Переменная | Какое значение ввести |
|---|---|
| `TELEGRAM_BOT_TOKEN` | Токен выделенного `@CBT_therapy_assistent_bot` из BotFather |
| `TELEGRAM_WEBHOOK_BOT_USERNAME` | `CBT_therapy_assistent_bot` для авторегистрации с Render. Проверьте лог подтверждения Bot API |
| `TELEGRAM_ALLOWED_USER_IDS` | Числовые ID согласованных личных аккаунтов через запятую |
| `TELEGRAM_WEBHOOK_SECRET` | Случайная строка из первого запуска `openssl rand -hex 32` |
| `INBOX_HMAC_KEY` | Второй независимый результат `openssl rand -hex 32` |
| `APPROVED_PROFILE_ID` | `closed-synthetic-uat-2026-11-30` |
| `APPROVED_TEXT_SHA256` | Одна строка из команды ниже |
| `CBT_SYNTHETIC_FREE_TEXT_REVIEW` | `1` включает свободные формулировки вымышленных ситуаций для допущенных аккаунтов после вступительного подтверждения. Значение `0` сохраняет профиль точных реплик |
| `GEMINI_API_KEY` | Ключ отдельного проекта Gemini в AI Studio |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite`, если именно она доступна без оплаты в выбранном проекте |
| `GEMINI_CALLS_PER_MINUTE`, `GEMINI_CALLS_PER_DAY` | Целые пределы в фактических RPM/RPD выбранного проекта и его TPM. Приложение ожидает `0 < RPM <= RPD <= 10000` |
| `DATABASE_URL` | Защищённая строка подключения роли `cbt_runtime` из отдельного Supabase-проекта |

Сформируйте список хешей из согласованного протокола UAT. Запускайте из корня репозитория.

```bash
python3 - <<'PY'
from hashlib import sha256
from pathlib import Path
import re

uat = Path("docs/product/uat-functional-mvp.md").read_text(encoding="utf-8")
messages = dict.fromkeys([*re.findall(r"`([^`\n]+)`", uat), "/status", "/help", "итог"])
print(",".join(sha256(message.encode("utf-8")).hexdigest() for message in messages))
PY
```

### Подключение роли Supabase

В [проекте Supabase](https://supabase.com/dashboard/project/wiyhewtjwhmttpeqmgwk) миграция `0001` и права роли `cbt_runtime` уже настроены. Через **Connect → Session pooler** возьмите имя хоста и порт из строки подключения этого проекта. Задайте пароль роли `cbt_runtime` через `\password cbt_runtime` в защищённой административной сессии `psql`, подключённой с проверкой TLS. `psql` запрашивает пароль без отображения и шифрует его на клиенте. Храните пароль роли в менеджере паролей. [Роли Supabase](https://supabase.com/docs/guides/database/postgres/roles) · [Команда psql](https://www.postgresql.org/docs/current/app-psql.html)

Для `DATABASE_URL` используйте строку Session Pooler с именем `cbt_runtime.wiyhewtjwhmttpeqmgwk` вместо `postgres.wiyhewtjwhmttpeqmgwk`, паролем роли `cbt_runtime` и параметрами `sslmode=verify-full&sslrootcert=system`, если endpoint использует сертификат от системного доверенного центра. Специальные символы пароля в URI должны быть percent-encoded. Для Supabase Session Pooler этого стенда задайте `sslrootcert=src/infrastructure/supabase-prod-ca-2021.crt`. Это публичный сертификат Supabase Root 2021 CA из дистрибутива провайдера. Для другой цепочки используйте корневой сертификат из настроек проекта. [TLS Supabase](https://supabase.com/docs/guides/database/connecting-to-postgres#connecting-with-ssl)

### Как получить свои Telegram ID

До регистрации webhook согласованные участники могут отправить боту `/start`. Владелец бота может посмотреть ID в ответе `getUpdates` через защищённый клиент. В выводе оставьте только ID приватных отправителей, выведите их себе в локальном терминале и перенесите непосредственно в `TELEGRAM_ALLOWED_USER_IDS`. Перепроверьте, что каждый ID принадлежит заранее согласованному участнику. Когда webhook уже установлен, `getUpdates` не работает. [Telegram getUpdates](https://core.telegram.org/bots/api#getupdates)

### Регистрация webhook

После успешного деплоя выполните в защищённом терминале. Введите origin из карточки Render и два значения Telegram в скрытых приглашениях. Команда проверяет готовность сервиса и имя бота, сохраняет очередь и останавливается, если бот уже подключён к другому URL. [Регистрация webhook в Telegram](https://core.telegram.org/bots/api#setwebhook)

```bash
python3 - <<'PY'
from getpass import getpass
import json
import re
from urllib.error import URLError
from urllib.request import Request, urlopen

with open("/dev/tty", encoding="utf-8") as terminal:
    print("Render origin (https://…onrender.com): ", end="", flush=True)
    origin = terminal.readline().strip().rstrip("/")
if not re.fullmatch(r"https://[a-z0-9][a-z0-9-]*\.onrender\.com", origin):
    raise SystemExit("Укажите HTTPS origin этого сервиса из Render.")
try:
    with urlopen(f"{origin}/healthz", timeout=30) as response:
        if response.status != 200 or response.url != f"{origin}/healthz":
            raise SystemExit("Сервис не прошёл healthcheck.")
except (URLError, TimeoutError):
    raise SystemExit("Сервис не прошёл healthcheck.") from None

token = getpass("TELEGRAM_BOT_TOKEN: ").strip()
secret = getpass("TELEGRAM_WEBHOOK_SECRET: ").strip()
if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token) or not re.fullmatch(
    r"[A-Za-z0-9_-]{32,256}", secret
):
    raise SystemExit("Проверьте формат значений Telegram.")

def bot_api(method, **payload):
    try:
        request = Request(
            f"https://api.telegram.org/bot{token}/{method}",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urlopen(request, timeout=20) as response:
            result = json.load(response)
    except (URLError, TimeoutError, ValueError):
        raise SystemExit(f"Сбой Telegram API при {method}.") from None
    if not result.get("ok"):
        raise SystemExit(f"Telegram API отклонил {method}.")
    return result["result"]

if bot_api("getMe").get("username", "").lower() != "cbt_therapy_assistent_bot":
    raise SystemExit("Токен принадлежит другому боту.")
endpoint = f"{origin}/telegram/webhook"
current = bot_api("getWebhookInfo").get("url")
if current and current != endpoint:
    raise SystemExit("Бот уже подключён к другому URL. Проверьте конфигурацию.")
allowed_updates = ["message", "callback_query"]
bot_api(
    "setWebhook",
    url=endpoint,
    secret_token=secret,
    max_connections=1,
    allowed_updates=allowed_updates,
    drop_pending_updates=False,
)
info = bot_api("getWebhookInfo")
if (
    info.get("url") != endpoint
    or set(info.get("allowed_updates", [])) != set(allowed_updates)
    or info.get("max_connections") != 1
):
    raise SystemExit("Telegram не подтвердил конфигурацию webhook.")
print("Webhook подтверждён. Обновлений в очереди:", info["pending_update_count"])
PY
```


### Инструментальный прогон Gemini на Render

Оператор задаёт уникальный `CBT_RENDER_PROBE_ID` для одного деплоя. Сервис использует разрешённые синтетические реплики, выделенные технические субъекты и обычный лимит Gemini. Проба запускает реальные ветки экстракции и safety из Python на Render. Она проверяет поля и ответ приложения в памяти без доступа к чатам участников. Логи содержат модель и `PASS` или `FAIL` для каждой ветки. Повтор того же идентификатора не расходует квоту. После фиксации результатов удалите значение переменной или установите пустое значение. Подтвердите живую доставку и UX отдельно по [протоколу UAT](../product/uat-functional-mvp.md).


### Отдельный повторный UAT для одного аккаунта

После явного согласования оператор задаёт в Render `CBT_UAT_NEW_RUN_SUBJECT` и уникальный `CBT_UAT_NEW_RUN_ID`. Псевдоним должен однозначно относиться к согласованному аккаунту в списке доступа. Запуск разрешён для завершённого учебного прогона с отказом допуска, без Halted, черновика или незавершённого Save. Новое пространство состояния открывается по `/start`. Первый запуск атомарно закрепляет единственный новый прогон в Supabase. Кнопки предыдущего прогона не принимаются. Пара переменных остаётся стабильной в течение нового прогона. При возврате прежней конфигурации прежние записи и блокировка сохраняются. Значения псевдонима не публикуются.


### Миграция 0002 и совместимость при выкладке

1. Убедитесь, что у исходных прогонов с прежней JSON-привязкой отсутствуют активный safety claim и входы `queued` или `checking`. При наличии таких входов остановите выкладку и дождитесь их обработки. Условие проверено для выделенного Supabase перед выкладкой.
2. Если на стенде работает версия с readiness только для `0001`, примените точный SQL из `migrations/0002_uat_run_binding.sql` в транзакции и временно оставьте запись `0001` в `cbt.schema_migration`. Ранняя блокировка таблицы сериализует исторические записи с переносом привязки и установкой триггера.
3. После готовности новой версии Render и подтверждения перенесённой привязки добавьте `0002` в `cbt.schema_migration` с SHA-256 **уже исполненного** файла. Между этими шагами не запускайте обычный migrator поверх staged-схемы, поскольку он повторит DDL. После фиксации ledger штатный migrator работает идемпотентно. В новой пустой БД применяется штатная команда миграций без ручной разбивки.
4. Для отката после фиксации версии используйте сборку, совместимую с `0002`. Более ранняя сборка с проверкой только `0001` перестанет проходить readiness. Устаревший writer не может заменить назначение через JSON или вновь поставить вход исходного прогона в очередь. Runtime-роль читает и создаёт строки привязки без прав изменять или удалять их.


### Операторское разрешение для закрытого синтетического прогона

Для адресной проверки U15 с того же допущенного аккаунта используется операторская запись в `cbt.uat_rehearsal_authorization`. Оператор согласовывает новый синтетический прогон и регистрирует разрешение для существующей привязки, когда связанный прогон завершён в Halted и в нём нет активной проверки, очереди или сохранения. Цель получает отдельный случайный идентификатор. Роль `cbt_runtime` может читать разрешение. В Render задаётся совпадающий `CBT_UAT_REHEARSAL_ID` при прежних `CBT_UAT_NEW_RUN_SUBJECT` и `CBT_UAT_NEW_RUN_ID`. Пользователь начинает с нового `/start`. После завершения проверки оператор может снять переменную при следующем деплое, сохранив состояния всех прогонов.

При выкладке поверх `0002` сначала примените SQL миграции `0003`. После проверки нового деплоя зафиксируйте контрольную сумму исполненного файла в `cbt.schema_migration` по схеме выше. Миграция `0004` хранит разрешения по паре из исходного аккаунта и идентификатора прогона. Для следующего закрытого теста оператор проверяет, что предыдущий прогон в Halted и без ожидающих операций, добавляет новое разрешение с новым назначением и задаёт его идентификатор в Render. Существующие разрешения и данные сохраняются. При выкладке поверх `0003` сначала применяется SQL, затем разворачивается код с поддержкой `0004`. После проверки выкладки фиксируется контрольная сумма исполненного SQL. Для отката после фиксации используйте сборку с поддержкой `0004`.
