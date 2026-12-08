# Telegram-бот в CRM: токен и привязка сотрудников (2026-12-08)

Бот один на всю сеть (решение от 25.08.2026 не меняется). Раньше токен задавался только
переменной `ADELANTE_TELEGRAM_BOT_TOKEN`, а сотрудник привязывал Telegram, отправив боту
контакт с тем же номером, что в профиле CRM.

## Решения

| # | Вопрос | Решение |
|---|---|---|
| 1 | Где токен | `network_settings` в Master DB, ключ `telegram_bot`: `{token, username}`. Вводит **только суперюзер** — «Налаштування → Telegram-бот». Наружу только маска (`<id бота>:••••` + 4 последних символа) |
| 2 | Проверка | При сохранении — `getMe`; не принят — 422, ничего не сохраняется. `username` из ответа нужен для ссылок `t.me/<бот>` |
| 3 | Запасной токен | Нет токена в CRM — `ADELANTE_TELEGRAM_BOT_TOKEN` (бэкенд, воркер, процесс бота). Удаление токена из CRM возвращает к нему |
| 4 | Смена без перезапуска | Воркер читает токен из Master DB с кэшем на минуту. Процесс бота берёт токен у backend'а (`GET /api/bot/config`) и раз в минуту проверяет; сменился — останавливает polling и поднимает бот с новым |
| 5 | Привязка по ссылке | «Мій профіль → Telegram → Підключити Telegram»: `POST /auth/me/telegram-link` → `t.me/<бот>?start=link_<код>`. Код в Redis (`tglink:<код>`), 10 минут, одноразовый. Бот на `/start link_<код>` вызывает `POST /api/bot/link-telegram-code` и привязывает этот Telegram к сотруднику — номер телефона не важен. Работает для администраторов (включая суперюзера) и мастеров |
| 6 | Конфликт | Этот Telegram уже у другого сотрудника той же таблицы — переносится на нового (у старого обнуляется) |
| 7 | Отвязка | `DELETE /auth/me/telegram` — кнопка «Відв'язати» в профиле |
| 8 | Привязка по контакту | Остаётся как была |
| 9 | Смена бота | Привязки (telegram_user_id) сохраняются, но писать человеку новый бот сможет только после того, как тот нажмёт «Старт» в новом боте |
| 10 | Права на X-Salon-Id | Эндпоинты `/telegram/bot` сетевые, но, как все эндпоинты суперюзера, требуют X-Salon-Id для проверки прав |

## API

- `GET /api/admin/v1/telegram/bot` → `{configured, source: crm|env|null, tokenMask, username, url}`
- `PUT /api/admin/v1/telegram/bot` `{token}` — проверить и сохранить
- `DELETE /api/admin/v1/telegram/bot` — убрать из CRM
- `POST /api/admin/v1/auth/me/telegram-link` → `{url, expiresInSeconds}`; 409 — бот не настроен
- `DELETE /api/admin/v1/auth/me/telegram` → профиль
- Bot API: `GET /api/bot/config` → `{token, username}`, `POST /api/bot/link-telegram-code` `{code, telegram_user_id}` → как `/identify`; 404 — ссылка недействительна

Миграция Master: `9d1f3b5c7e2a_network_settings` (expand-only).
