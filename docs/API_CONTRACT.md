# Контракт API

Все ответы JSON, кроме загрузок и выдачи аудио. OpenAPI: `/docs`.

## Состояние и очередь

- `GET /health` → `{"status":"ok","bot_enabled":false,"database":"ok"}`.
- `GET /api/calls?q=<строка>&review_status=<статус>` → звонки, отсортированные по убыванию приоритета. Поиск охватывает оператора, выжимку и текст реплик.
- `GET /api/calls/{call_id}` → звонок, сегменты транскрипта, замечания и сообщения чата.
- `GET /api/calls/{call_id}/audio` → исходная запись; 404, если её нет.

Основные поля звонка: `id`, `agent_name`, `customer_address`, `source_file`, `duration_seconds`, `processing_status`, `processing_stage`, `processing_error`, `review_status`, `priority_score`, `priority_reasons`, `summary`, `final_feedback`, `finding_count`.

## Загрузка и анализ

- `POST /api/calls` — `multipart/form-data`: `file` (необязательно), `transcript` (необязательно), `agent_name`, `customer_address`. Должен быть передан файл или транскрипт. Максимальный размер файла 100 МБ.
- `POST /api/calls/batch` — `multipart/form-data`, одно или несколько полей `files`, максимум 30 файлов; добавляет записи в очередь обработки.
- `PUT /api/calls/{call_id}/transcript` — JSON `{"transcript":"00:12 Оператор: ...\\n00:16 Клиент: ..."}`. Пересоздаёт сегменты и черновые замечания.
- `POST /api/calls/{call_id}/summary/regenerate` → `{"summary":"...","provider":"local-template"}`.
- `POST /api/calls/{call_id}/reanalyze` → новая версия черновых замечаний и приоритета.

Каждая строка транскрипта: необязательный таймкод (`мм:сс` или `чч:мм:сс`), роль `Оператор`/`Клиент`, двоеточие и текст реплики. Реплики без явной роли сохраняются как `unknown`.

## Решение руководителя

- `POST /api/findings/{finding_id}/decision` — JSON: `{"decision":"accepted|edited|rejected","note":"...","suggestion":"..."}`. Поле `suggestion` используется при `accepted` и `edited`. Отклонённые замечания исключаются из итоговой обратной связи.
- `POST /api/calls/{call_id}/review/complete` — сохраняет статус разбора и итоговую обратную связь из подтверждённых/уточнённых замечаний.
- `POST /api/calls/{call_id}/chat` — JSON `{"message":"..."}`. Демо-помощник сохраняет диалог; команда «перегенерируй выжимку» обновляет сводку по транскрипту.

## Тарифы

- `GET /api/tariffs` → тарифы последнего опубликованного снимка, базовая месячная цена (null, если отсутствует), скорость, промо-условия и пометка, что доступность проверяется по адресу.
- `POST /api/tariffs/check` — `multipart/form-data`, поле `address`. Ответ: `status=available|unavailable|unknown`; если адреса нет в справочнике, возвращается `unknown` и пустой список предложений.

Невалидные данные дают HTTP 422, неизвестный звонок/эпизод — 404. Файл неподдерживаемого типа — 415, файл больше лимита — 413.

При аудиозагрузке Compose возвращает queued, затем worker устанавливает processing и analysis_ready либо failed с processing_error. Файл с готовым текстом обрабатывается по переданной расшифровке. В детальной карточке segments[].words содержит пословные таймкоды ASR или null для ручного текста. model_report содержит полный ответ блока 3, если он запускался. Для ручного текста блок 3 получает границы сегмента с пометкой timing=segment. У замечаний модели confidence может быть null.

Внутренняя сеть Compose: POST /emotions принимает массив {id,text} и возвращает словарь текстовых оценок по ID. POST /analysis принимает звонок по контракту блока 3 и возвращает findings, recommendations, pending и историю проверок. Порты сервиса analysis доступны только внутри сети Compose.

POST /api/calls/{call_id}/transcribe возвращает 202 и повторяет ASR после сбоя для записи без транскрипта. Для готовой расшифровки повторяется только анализ через reanalyze.

При недоступном провайдере текст сохраняется, статус звонка становится failed. Через внутренний POST /fact сервис analysis проверяет одну цену по закреплённому snapshot_id. POST /policy возвращает insufficient при отсутствии внешнего источника регламента.

Модели-фактчекеру доступна функция read_skynet_catalogue. Она читает восемь представлений tariff_tool из снимка звонка: тарифные факты, предложения по регионам, доступность домов, модели и условия получения оборудования, ТВ-пакеты, их привязку к тарифам и состав каналов. Требуется поддержка function calling у провайдера. Пустая выдача означает отсутствие подтверждения.

Пример чтения через внутренний POST /fact:

```json
{"snapshot_id":"1","catalogue_query":{"resource":"equipment_offer","filters":{"tariff_code":"t-100","acquisition":"purchase"},"offset":0}}
```

Ответ содержит snapshot_id, resource, rows и next_offset. На странице до 20 строк с URL и временем наблюдения. Модель последовательно связывает строки по кодам оборудования, тарифа и пакета. Для проверки утверждения поле catalogue_query можно передать вместе с claim и conditions: проверяющий получит строки в причине ответа unknown, если применимость на дату звонка не подтверждена.
