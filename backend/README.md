# Adelante CRM — backend

Multi-tenant SaaS для сети салонов. Архитектурные решения: `frontend_review.md` не относится к backend; полный документ — в плане `backend-purring-leaf.md` (Claude Code plans).

## Состав

- `app/` — FastAPI: Admin API (`/api/admin/v1`, JWT, camelCase-конверт `{data, meta}`), Bot API (`/api/bot`, X-API-Key), Booking API (`/api/booking/{slug}`, публичный)
- `app/api/admin/` — доменные роутеры по файлам: auth, records (календарь+overview), staff, clients, services, reviews, audit, finances; спецификация — артефакт «Adelante CRM API»
- `app/tenancy/` — роутинг по `X-Salon-Id`: L1 in-memory engines + L2 Redis, фолбэк в Master DB
- `workers/` — Celery: публикация outbox, напоминания за 30 минут, отправка в Telegram/на сайт
- `ws/` — WebSocket-сервис push-уведомлений в админку
- `migrations/master`, `migrations/shard` — два независимых Alembic-окружения
- `cli.py` — `salonctl`: создание салонов, миграции по всем шардам

## Локальный запуск

```bash
cp ../.env.example ../.env         # заполнить секреты
docker compose -f ../docker-compose.yml up -d postgres-master postgres-shards redis

pip install -e .[dev]              # или: uv pip install -e .[dev]

# Первичные миграции (после первого изменения моделей):
salonctl migrate revision --env master -m "init master"
salonctl migrate master
# Для shard-autogenerate нужна эталонная пустая БД:
#   создать вручную, затем
salonctl migrate revision --env shard -m "init shard" --db-url postgresql+psycopg://...

# Создание салона (пароль роли шарда — через переменную окружения):
salonctl salon create --name "Demo" --slug demo --secret-env SALON_DEMO_DB_PASSWORD

# Первый администратор — сразу суперюзер и с привязкой к салону:
salonctl administrator create --email admin@example.com --password '...' \
    --first-name Адмін --salon demo --superuser
# Уже существующему администратору:
salonctl administrator add-salon admin@example.com --salon demo
salonctl administrator superuser admin@example.com          # --revoke — снять

# Прогон новой shard-миграции по всем салонам:
salonctl migrate shards

uvicorn app.main:app --reload                          # API
celery -A workers.celery_app:celery worker -Q default,notifications -l info
celery -A workers.celery_app:celery beat -l info       # строго один инстанс
uvicorn ws.main:app --port 8001                        # WS-notifier
```

`salonctl` ищет `alembic.*.ini` и `migrations/` в `$ADELANTE_BACKEND_DIR`, рядом с `cli.py`
или в текущем каталоге (в docker-образе — `/backend`).

## Права доступа

Роли — `master`, `administrator` и флаг `is_superuser` у администратора
(матрица — `web/docs/ACCESS.md`). Проверяются на бекенде зависимостями
`CurrentUser` / `AdminUser` / `SuperUser` (`app/api/security.py`):

- мастер — только свои записи (`master_id`) и свои клиенты (есть запись к нему в
  салоне, в любом статусе); чужое — `404`;
- администратор — всё, кроме `/finances/*`, экспортов, зарплат и статистики сотрудников;
- суперюзер — всё; только он создаёт, меняет и увольняет администраторов и выдаёт флаг.

Роль, салоны и `is_superuser` лежат в JWT; `/auth/refresh` перечитывает их из БД.
Увольнение из салона делает привязку к салону неактивной — салон пропадает из токена.

## Записи

- В записи несколько услуг (`serviceIds[]` → `services[]`, таблица `record_services`):
  их подряд выполняет один мастер, длительность и цена суммируются.
- Мастер необязателен (`master: null` — очередь «Без майстра»), фильтр
  `GET /records?withoutMaster=true`, назначение — `PATCH` с `masterId`.
- Завершение (`POST /records/{id}/complete`) — только заметки и фото, ставит
  `paymentStatus=unpaid`; без мастера — `409`.
- Оплата — `POST /records/{id}/payment` (администратор): чек с `recordId` на полную
  сумму записи, разбивка по способам оплаты допустима. Отмена чека возвращает
  записи `unpaid`.
- Время: в БД — UTC; всё «локальное» (границы дня, рабочие часы, тексты
  уведомлений, отчёты по дням) — в `Europe/Kyiv` (`app/timeutils.py`). Время без
  зоны во входящих данных считается киевским.

## Уведомления

Outbox → Celery (`workers/tasks/outbox.py`) → Telegram / WebSocket:

- мастеру — новая запись к нему, перенос, отмена, передача другому мастеру;
- администраторам — каждая новая запись; для записей без мастера — ещё перенос и отмена;
- клиенту — напоминание о визите (`scheduled` и `confirmed`) за N минут, N — настройка
  салона (по умолчанию 30); Telegram или SMS — см. «SMS-нагадування» ниже;
- автору изменения уведомление о его же действии не отправляется;
- WebSocket: мастер получает только события своих записей.

Бот не создаёт записи: клиента ведёт на сайт записи, мастеру показывает записи на
день. Telegram привязывается по контакту — телефон ищется среди администраторов,
мастеров и клиентов (`POST /api/bot/link-telegram`).

Отправка в Telegram (`workers/telegram.py`) повторяется только на временных сбоях
(сеть, 429, 5xx); остальные 4xx (бот заблокирован, неверный токен) — предупреждение в
лог. Токен бота в логи не попадает.

## SMS-нагадування

Спецификация и принятые уточнения — `docs/sms-reminders.md` (раздел «Уточнения при реализации»).

- Канал — у клиента (`clients.reminder_channel`: `auto` | `telegram` | `sms` | `none`); меняют
  администратор в карточке клиента и сам клиент в боте («🔔 Нагадування»). Telegram не доставил
  (4xx или исчерпаны повторы) — сразу одно запасное SMS.
- Время — `GET/PATCH /settings/notifications` (`reminderLeadMinutes`, 15…1440, по умолчанию 30).
- Доставка — `workers/tasks/reminder_delivery.py` (очередь `notifications`); журнал отправок —
  `reminder_deliveries` в шарде салона, уникален по `(event_id, channel)`. Статусы SMS — опрос
  AlphaSMS раз в 5 минут (`poll_sms_statuses`).
- Провайдер — `app/notifications/sms/`: `console` (по умолчанию, пишет в лог) и `alphasms`
  (JSON API v1.5, `https://alphasms.ua/api/json.php`).
- Свой кабинет AlphaSMS у салона — `GET/PATCH /settings/sms` (`apiKey` наружу только маской,
  `sender` — альфа-имя) и `POST /settings/sms/check` (баланс, без отправки). Хранится в
  `settings` шарда под ключом `sms`. Ключ салона задан — SMS идут через него независимо от
  `ADELANTE_SMS_PROVIDER`; не задан — общий провайдер окружения.
- Переменные окружения:

  | Переменная | По умолчанию | Назначение |
  |---|---|---|
  | `ADELANTE_SMS_PROVIDER` | `console` | `console` или `alphasms` (для салонов без своего ключа) |
  | `ADELANTE_SMS_SENDER` | `ADELANTE` | Альфа-имя, активированное у провайдера |
  | `ADELANTE_ALPHASMS_API_KEY` | — | Общий API-ключ AlphaSMS (секрет, в логи не пишется) |
  | `ADELANTE_ALPHASMS_API_URL` | `https://alphasms.ua/api/json.php` | Адрес API |
  | `ADELANTE_SMS_PRICE_UAH` | `3.19` | Цена сегмента для отчёта |

- Отчёт — `GET /reports/sms` (суперюзер, по салонам сети); история клиента —
  `GET /clients/{id}/reminders`; бот — `GET/PUT /api/bot/clients/by-telegram/{tgUserId}/reminders`.
- Включение на проде: API-ключ и альфа-имя салона в «Налаштування → Нагадування → SMS (AlphaSMS)»
  (перезапуск не нужен). Либо общий ключ: `ADELANTE_SMS_PROVIDER=alphasms`,
  `ADELANTE_ALPHASMS_API_KEY=...` у `worker` → перезапуск. Миграции: Master
  (`clients.reminder_channel`) и шарды (`reminder_deliveries`), обе expand-only.

## Склад и отчёты

Спецификация — `web/docs/BACKEND.md` (разделы 5 и 6).

- `/inventory/*` (`app/api/admin/inventory.py`): остаток меняется только движениями
  (`stock_movements`), под `FOR UPDATE` строки товара; в минус не уходит (`409`). Списание
  расходников по записи — `POST /records/{id}/consumables` (мастер — по своей записи).
- `/reports/*` (`app/api/admin/reports.py`): выручка — неотменённые чеки по дате чека; по
  мастерам и услугам — чеки с `record_id`, выручка записи делится между услугами пропорционально
  цене. Денежные показатели — только суперюзеру.

## График работы (смены)

Рабочее время — смены по дням (`staff_shifts`): мастера и администраторы, отметки відпустка /
лікарняний, границы — часы салона, массовое заполнение — `docs/shifts.md` (бриф для фронтенда —
`docs/frontend-shifts.md`). Уведомления о записях получают администраторы, которые сейчас на смене,
и суперюзеры всегда.

## Розклад

Графики мастеров на период, сводка записей по дням, способы оплаты для администратора,
выключатель напоминания в записи, отмена списания расходника — `docs/calendar.md`
(бриф для фронтенда — `docs/frontend-calendar.md`).

## Налаштування салону и отзывы

`/settings/salon`, `/settings/schedule` (администратор) и ссылка на отзыв клиенту после визита —
`docs/reviews-settings.md` (бриф для фронтенда — `docs/frontend-reviews-settings.md`).

## Категории услуг, штрихкод, длительность записи

Категории услуг — отдельная сущность (`service_categories`, системная «Інше»), штрихкод товара,
сортировка склада по марже, ручной конец записи (`endAt`) — `docs/categories-barcode-end.md`
(бриф для фронтенда — `docs/frontend-categories-barcode-end.md`).

## Лояльність і рахунки клієнтів

Спецификация и принятые уточнения — `docs/loyalty-accounts.md` (раздел 15).

- **Особовий рахунок** (депозит / долг) и **кешбек-рахунок** карты — в Master DB, общие для сети.
  Баланс меняется только в `app/services/ledger.py`: `FOR UPDATE` счёта, неизменяемый журнал
  `account_transactions`, уникальный ключ идемпотентности, сторно один раз. Пополнение и возврат
  депозита кассы салона не трогают.
- **Оплата** со счёта, кешбэком и бонусными услугами (`app/services/payments.py`): блокировки шарда →
  списание в Master и коммит → чек в шарде и коммит; ошибка шарда — сторно. Итог считает сервер
  (`app/services/checkout.py`): бонусные строки, одна наибольшая скидка (личная, % или фиксированная
  карты); `GET /records/{id}/checkout` и `GET /finances/receipts/checkout` — предпросмотр,
  `expectedTotal` → 409 при устаревшем. `Idempotency-Key` — тот же чек при повторе.
- **Системные способы оплаты** «Особовий рахунок» (`account`) и «Кешбек» (`bonus`) — по одному в
  салоне, без кассы: их операции пишутся с `cash_register_id = NULL`.
- **Асинхронно** (outbox → `workers/tasks/loyalty.py`): факт визита по карте, счётчики, начисление
  кешбэка, прогресс бонусных услуг; отмена чека — сторно всего. Beat: сгорание кешбэка по сроку
  (FIFO, 03:30 UTC); ночная сверка (`workers/tasks/integrity.py`) сторнирует «висящие» списания и
  переотправляет потерянные события оплаты.
- Бот: «Мій баланс» — `GET /api/bot/clients/by-telegram/{tgUserId}/loyalty`.

## Тесты

```bash
pip install -e .[dev]
pytest            # нужен запущенный Docker
```

`tests/conftest.py` поднимает PostgreSQL и Redis через testcontainers, прогоняет миграции через
`salonctl` и создаёт суперюзера; тесты ходят в API через `TestClient`, у каждого модуля свой
салон. Воркер проверяется в eager-режиме Celery с подменённой отправкой в Telegram.

## Выкатка «Лояльність і рахунки клієнтів» (2026-10-13)

1. **Проверить `clients.card_number`**: миграция `c3f9e1a7b2d4` удаляет колонку и падает, если в ней
   есть непустые номера (их не переносим — выдать картами лояльности или очистить).
2. **Остановить api, worker и beat** — это contract-шаг: код до выкатки читает `card_number`.
3. `salonctl migrate master` и `salonctl migrate shards`. Шард-миграции: системные способы оплаты
   (созданные вручную способы типа `bonus` становятся `other`), чек без кассы, снапшоты скидки и
   карты в записи и чеке, `record_services.is_bonus`.
4. Запустить api, worker, beat (новые задачи: `burn-expired-cashback`, сверка в `integrity-check`),
   ws и bot с новым кодом.
5. Суперюзер настраивает «Налаштування → Лояльність»: типы карт, салоны, уровни, бонусные правила.
   До этого карты не выдаются; личная скидка клиента (`discountPercent`) применяется к оплатам сразу.

## Выкатка изменений от 2026-09-28

1. **Остановить api, worker и beat.** Среди shard-миграций есть contract-шаги:
   `d9a3b5c7e1f0` — удаление `records.service_id`, `a8c2e4f6b1d3` — замена
   `staff_schedules` / `schedule_exceptions` сменами `staff_shifts`, `b3d5f7a9c1e2` —
   `services.category` → `service_categories`; код до этой выкатки использует удаляемое и
   падал бы.
2. `salonctl migrate master` и `salonctl migrate shards`. Кроме удаления
   `records.service_id` миграции только расширяют схему (новые колонки с default,
   `record_services` с переносом услуг существующих записей, таблицы склада с базовыми
   категориями) и переводят старые записи журнала изменений на украинский.
3. **Выдать флаг суперюзера** владельцу: `salonctl administrator superuser <email>`.
   Без этого раздел «Фінанси», экспорты и зарплаты недоступны никому.
4. Задать `ADELANTE_FRONTEND_URL`, `ADELANTE_BOOKING_BASE_URL`, `ADELANTE_SMTP_*`,
   при необходимости `ADELANTE_CORS_ORIGINS` (см. `.env.example`).
5. Запустить api, worker, beat, ws и bot с новым кодом.

## Правила

- **Миграции шардов** прогоняются на весь флот неатомарно → каждая миграция обязана быть backward-compatible (expand → migrate → contract).
- **Master DB**: Client / Administrator / Master — только soft-delete (`is_active=false`); на них ссылаются шард-БД, физическое удаление оставит висячие ссылки.
- **Записи**: из админки двойная запись мастера допустима; Booking проверяет рабочие часы и занятость слота в сервис-слое (advisory lock). Не добавлять unique-constraint на (master_id, start_at).
- **Сессии БД** (`TenantSession`, `MasterSession`) коммитятся до отправки ответа (`Depends(..., scope="function")`).
- Время храним в UTC (`timestamptz`); локальное время — всегда `Europe/Kyiv` (`salons.timezone` не используется).
