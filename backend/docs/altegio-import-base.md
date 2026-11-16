# Импорт и экспорт в формате Altegio: общая часть

Спецификация общей инфраструктуры. Её используют три задачи:

- `altegio-services.md` — каталог услуг;
- `altegio-inventory.md` — склад: номенклатура, журнал операций;
- `altegio-finances.md` — журнал финансовых операций.

Образцы файлов от заказчика — `import_examples/` в корне основной рабочей копии, в git их нет. В журналах
склада и финансов реальные имена клиентов и личные комментарии, поэтому в репозиторий они не попадают.
В `backend/tests/fixtures/altegio/` лежит только `services.xls` (персональных данных нет). Тесты склада и
финансов собирают обезличенные файлы с теми же заголовками через openpyxl, `.xls`-специфику проверяет
тест на `services.xls`.

Решения согласованы 2026-11-16:

| # | Решение |
|---|---|
| 1 | Экспорт — колонки и заголовки Altegio один в один, файл `.xlsx`. Наш экспорт читается нашим импортом |
| 2 | Импорт читает `.xls` (как отдаёт Altegio) и `.xlsx` |
| 3 | Журналы склада и финансов импортируются как история. Каждый импорт — пакет, который можно откатить |
| 4 | Повторный импорт того же файла не создаёт дублей: соответствие внешних объектов нашим хранится в `external_refs` |
| 5 | Цены и длительности, свои у каждого мастера, в эти задачи не входят |
| 6 | Все изменения схемы для трёх задач — в одной миграции общей части, чтобы задачи не конфликтовали |

---

## 1. Модель данных (шард)

### `external_refs`

Соответствие «объект во внешней системе → наш объект».

| Поле | Тип | Значение |
|---|---|---|
| `source` | VARCHAR(16), PK | `altegio` |
| `entity` | VARCHAR(32), PK | `service`, `service_category`, `master`, `product`, `stock_movement`, `cash_register`, `finance_operation` |
| `external_id` | VARCHAR(128), PK | ID во внешней системе или ключ строки (см. задачи) |
| `internal_id` | UUID | ID нашего объекта. FK нет: сущности разные, мастер лежит в Master DB |
| `import_batch_id` | UUID, null, FK `import_batches.id` | Пакет, который создал ссылку |
| `created_at`, `updated_at` | timestamptz | |

Индекс `(entity, internal_id)`.

### `import_batches`

Один загруженный файл — один пакет.

| Поле | Тип | Значение |
|---|---|---|
| `id` | UUID, PK | |
| `source` | VARCHAR(16) | `altegio` |
| `kind` | VARCHAR(32) | `services`, `inventory`, `finances` |
| `file_name` | VARCHAR(255) | |
| `status` | VARCHAR(16) | `completed`, `rolled_back` |
| `stats` | JSONB | Счётчики задачи: `{"created": 10, "updated": 2, …}` |
| `errors` | JSONB | Список строк ошибок |
| `period_from`, `period_to` | timestamptz, null | Диапазон дат в журнале |
| `author_id`, `author_name` | | |
| `created_at` | timestamptz | |
| `rolled_back_at` | timestamptz, null | |
| `rolled_back_by_id`, `rolled_back_by_name` | | |

Индекс `(kind, created_at)`.

### Новые колонки (expand-only, nullable)

| Таблица | Колонка | Тип | Задача |
|---|---|---|---|
| `stock_movements` | `counterparty` | VARCHAR(255) | Склад: поставщик или получатель |
| `stock_movements` | `cost_amount` | Numeric(12,2) | Склад: себестоимость движения, снимок |
| `stock_movements` | `import_batch_id` | UUID, FK, индекс | Склад: пакет импорта |
| `stock_movements` | `affects_stock` | Boolean, NOT NULL, server default `true` | Склад: `false` — историческое движение, остаток не меняло |
| `stock_movements` | `external_purpose` | VARCHAR(64) | Склад: «Призначення» из файла как есть, для экспорта обратно |
| `finance_operations` | `counterparty` | VARCHAR(255) | Финансы: контрагент текстом |
| `finance_operations` | `document_number` | VARCHAR(64) | Финансы: № документа из внешней системы |
| `finance_operations` | `import_batch_id` | UUID, FK, индекс | Финансы: пакет импорта |

Миграция одна: `altegio_import_base`. Новый код её колонки только читает или заполняет, старый — не
трогает. Всё expand-only.

---

## 2. Чтение и запись таблиц: `app/services/spreadsheet.py`

### Чтение

`read_table(content: bytes) -> Table` — первый лист.

- Формат определяется по сигнатуре: `D0 CF 11 E0` — `.xls` (xlrd), `PK` — `.xlsx` (openpyxl, `read_only`,
  `data_only`). Иначе — `SpreadsheetError("Не вдалося прочитати файл — очікується .xls або .xlsx")`.
- `.xls` открывается с `ignore_workbook_corruption=True`: xlrd считает файлы Altegio повреждёнными.
- Даты `.xls` (тип ячейки date) переводятся в `datetime`. В образцах Altegio даты — строки
  `2026-11-05 11:25:00`.
- Лимит — 10 МБ (`SpreadsheetError`).
- `Table.headers: list[str]` — первая строка, `strip()`.
- `Table.rows: list[Row]` — остальные строки, полностью пустые пропускаются. `Row.number` — номер строки
  в Excel (с 2), `Row.get(header)` — значение по заголовку (`None`, если колонки нет).
- `Table.require(*headers)` — нет колонок → `SpreadsheetError("Немає колонок: …")`.

Хелперы для значений:

| Функция | Что делает |
|---|---|
| `cell_text(v)` | `None` → `""`; float без дробной части → без `.0`; `html.unescape`; `strip()` |
| `cell_decimal(v)` | `""` → `None`; строка с запятой и пробелами → `Decimal`; не число → `ValueError` |
| `cell_datetime(v)` | `datetime` или строка `YYYY-MM-DD HH:MM[:SS]`; время без зоны — киевское (`app/timeutils.py`) → UTC |
| `cell_id(v)` | ID Altegio: `1541406.0` → `"1541406"` |

### Запись

`xlsx_response(sheet_title, headers, rows, filename) -> StreamingResponse` — openpyxl, первая строка
жирная, ширина колонок по содержимому (не шире 60), `Content-Disposition` с именем в UTF-8
(`filename*=UTF-8''…`), потому что имена украинские.

Существующие импорты (`clients`, `inventory`) не переводятся — это вне задачи.

---

## 3. Сервис пакетов и ссылок: `app/services/imports.py`

```python
async def start_batch(session, *, kind, file_name, author) -> ImportBatch
async def finish_batch(session, batch, *, stats, errors, period_from=None, period_to=None) -> None
async def get_ref(session, entity, external_id) -> uuid.UUID | None
async def get_refs(session, entity) -> dict[str, uuid.UUID]
async def put_ref(session, entity, external_id, internal_id, batch) -> None  # upsert
async def delete_ref(session, entity, external_id) -> None
async def drop_refs(session, batch) -> None  # при откате
async def lock_batch(session, batch_id, kind) -> ImportBatch  # 404, другой kind — 404, rolled_back — 409
def mark_rolled_back(batch, author) -> None
```

`source` по умолчанию `altegio`.

## 4. API

`GET /imports?kind=inventory` — история пакетов салона, новые сверху, пагинация `page`/`perPage`.

Права: `kind=finances` — суперюзер, остальные — администратор.

```json
{
  "data": [
    {
      "id": "…",
      "kind": "inventory",
      "fileName": "Складські_операції….xls",
      "status": "completed",
      "stats": { "movements": 115 },
      "errors": [],
      "periodFrom": "…",
      "periodTo": "…",
      "author": { "id": "…", "name": "Герман" },
      "createdAt": "…",
      "rolledBackAt": null,
      "rolledBackBy": null
    }
  ],
  "meta": { "page": 1, "perPage": 20, "total": 1 }
}
```

Откат — в задачах, у каждой своя логика: `POST /inventory/imports/{id}/rollback`,
`POST /finances/imports/{id}/rollback`. Каталог услуг не откатывается: повторный импорт идемпотентен,
а лишнюю услугу можно архивировать.

---

## 5. Фронтенд

`web/src/widgets/import-history/` — компонент `ImportHistoryDrawer`:

- props: `kind`, `open`, `onClose`, `onRollback?: (batchId) => Promise<unknown>`, `statLabels?` — подписи ключей `stats`;
- таблица: дата, файл, автор, счётчики из `stats`, период, статус (тег «Відкочено»);
- при наличии ошибок — раскрывающийся список;
- кнопка «Відкотити» с `Popconfirm`, только для `completed` и только если передан `onRollback`.

Задачи подключают его на своих страницах. После отката виджет сам инвалидирует `importKeys.all`, данные страницы инвалидирует мутация отката задачи.

После изменения схемы API надо перегенерировать типы: `npm run api:generate`.

---

## 6. Тесты

- `read_table` на трёх образцах Altegio (`.xls`) и на `.xlsx`, созданном openpyxl;
- мусорный файл → `SpreadsheetError`;
- хелперы значений: `"6,5"`, `1541406.0`, `Зв&#039;язок`, дата строкой;
- `put_ref` — upsert, `get_refs`;
- `GET /imports`: права по `kind`, пагинация;
- миграция совпадает с моделями (`test_migrations.py` уже это проверяет).
