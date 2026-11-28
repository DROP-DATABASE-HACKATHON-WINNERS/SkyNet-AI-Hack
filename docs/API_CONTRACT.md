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

Если заданы `REDIS_URL` и `ROUTERAI_API_KEY`, аудиофайлы автоматически ставятся в очередь RQ. Worker нормализует запись через FFmpeg и запрашивает расшифровку моделью `openai/gpt-audio-mini` по RouterAI Chat Completions API. Модель возвращает черновые роли и ориентировочные таймкоды; эмоции не распознаются. Без RouterAI можно задать `ASR_MODEL` для локального `faster-whisper`.

## Решение руководителя

- `POST /api/findings/{finding_id}/decision` — JSON: `{"decision":"accepted|edited|rejected","note":"...","suggestion":"..."}`. Поле `suggestion` используется при `accepted` и `edited`. Отклонённые замечания исключаются из итоговой обратной связи.
- `POST /api/calls/{call_id}/review/complete` — сохраняет статус разбора и итоговую обратную связь из подтверждённых/уточнённых замечаний.
- `POST /api/calls/{call_id}/chat` — JSON `{"message":"..."}`. Демо-помощник сохраняет диалог; команда «перегенерируй выжимку» обновляет сводку по транскрипту.

## Тарифы

- `GET /api/tariffs` → активные тарифы, цена «от», скорость, промо-условия и пометка, что доступность проверяется по адресу.
- `POST /api/tariffs/check` — `multipart/form-data`, поле `address`. Ответ: `status=available|unavailable|unknown`; если адреса нет в справочнике, возвращается `unknown` и пустой список предложений.

Невалидные данные дают HTTP 422, неизвестный звонок/эпизод — 404. Файл неподдерживаемого типа — 415, файл больше лимита — 413.
