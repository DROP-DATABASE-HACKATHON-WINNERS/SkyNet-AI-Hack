# Контракт API

Все ответы JSON, кроме загрузок и выдачи аудио. OpenAPI: `/docs`.

Основной сайт использует `/api/calls` для S3-записей. Этот контракт сохраняет публичный список трёх звонков, доступ к аудио с `Range` и защищённую загрузку. `GET /api/calls/{id}` возвращает готовую расшифровку в `transcript` или `null`. Каждая реплика содержит `at` и `end` в секундах, `speaker` и `text`. Внутренние расшифровки доступны после входа. Размеченные записи руководителя включают `operatorId`, `operatorName` и `priorityScore`. Неавторизованные запросы не получают имена и email из справочника операторов.

Сценарий руководителя доступен под `/api/review` после `POST /api/calls/session`. `GET /api/review/operators` читает справочник. `POST /api/review/operators/import` принимает `{ "csv": "Имя;Email\n…" }`. `GET /api/review/calls/{id}` читает разбор и черновик. `PUT /api/review/calls/{id}` сохраняет назначенного оператора, резюме, тему и текст. `POST /api/review/calls/{id}/chat` принимает `message`, короткую `history` и `action` (`question`, `summary`, `feedback` или `review`). `POST /api/review/calls/{id}/send` передаёт сохранённое письмо внутреннему почтовому сервису. Повторная отправка того же письма после подтверждённого или неизвестного результата блокируется.

Ниже описан контракт командного пайплайна. В автономном `api.workspace:app` его пути начинаются с `/api`. На основном сайте при `SKYNET_WORKSPACE_ENABLED=1` вместо `/api` используется `/api/workspace`, а запросы требуют сессию, полученную через `/api/calls/session`.

## Состояние и очередь

- `GET /health` → `{"status":"ok","bot_enabled":false,"database":"ok"}`.
- `GET /api/calls?q=<строка>&review_status=<статус>` → звонки, отсортированные по убыванию приоритета. Поиск охватывает оператора, выжимку и текст реплик.
- `GET /api/calls/{call_id}` → звонок, сегменты транскрипта, замечания и сообщения чата.
- `GET /api/calls/{call_id}/audio` → исходная запись; 404, если её нет.

Основные поля звонка: `id`, `agent_name`, `customer_address`, `source_file`, `duration_seconds`, `processing_status`, `processing_stage`, `processing_error`, `review_status`, `priority_score`, `priority_reasons`, `summary`, `final_feedback`, `finding_count`.

## Загрузка и анализ

- `POST /api/calls` — `multipart/form-data`: `file` (необязательно), `transcript` (необязательно), `agent_name`, `customer_address`. Должен быть передан файл или транскрипт. Максимальный размер файла 100 MiB.
- `POST /api/calls/batch` — `multipart/form-data`, одно или несколько полей `files`, максимум 30 файлов; добавляет записи в очередь обработки.
- `PUT /api/calls/{call_id}/transcript` — JSON `{"transcript":"00:12 Оператор: ...\\n00:16 Клиент: ..."}`. Пересоздаёт сегменты и черновые замечания.
- `POST /api/calls/{call_id}/summary/regenerate` → `{"summary":"...","provider":"local-template"}`.
- `POST /api/calls/{call_id}/reanalyze` → новая версия черновых замечаний и приоритета.

Каждая строка транскрипта: необязательный таймкод (`мм:сс` или `чч:мм:сс`), роль `Оператор`/`Клиент`, двоеточие и текст реплики. Реплики без явной роли сохраняются как `unknown`.

### Одноканальный MP3

Передайте файл в `POST /api/calls` и дождитесь статуса `analysis_ready` в `GET /api/calls/{call_id}`. Настройка каналов для моно не требуется. В ответе `segments[].speaker` содержит оценку роли по тексту фрагмента.

| Значение | Пример распознанного текста |
|---|---|
| `operator` | «Чем могу вам помочь?» |
| `client` | «У меня пропал интернет». |
| `unknown` | «Добрый день». Также возвращается при совпадении признаков обеих ролей. |

В `segments[].words[]` сохраняются распознанные слова с полями `text`, `start_ms` и `end_ms`. Время отсчитывается от начала записи.

## Блок 1

В `dima_a1_blok1` реализованы загрузка → очередь RQ `audio` → worker → сохранение Блока 1; это контракт текущего кода, не заявление о развёртывании. API по инструкции запускается на **8000**, OpenAPI JSON — `/openapi.json`; `/health` проверяет SQL, не очередь или GPU. Настройка моделей, env-load и общих БД/аудиопутей — в [README](../README.md#блок-1-фоновая-транскрибация).

Оба upload-эндпоинта дополнительно принимают form-поля:

| Поле | Значения и поведение |
| --- | --- |
| `transcript_mode` | `mixed` по умолчанию; `separate` включается только явно. Mono/stereo в `mixed` поступает в ASR и диаризацию как mono (stereo усредняется). |
| `left_role` | `unknown` по умолчанию, либо `operator`/`customer` **только для separate** по проверенным метаданным; правому каналу назначается противоположная роль. Известная роль с `mixed` — 400. |

`separate` требует **один настоящий stereo-файл**, где левый/правый каналы независимо записывают участников; проверка числа каналов не доказывает происхождение записи. При неизвестных метаданных текстовая эвристика может оставить роль `unknown`; имя оператора в форме не является метаданными канала. Каждый файл batch — отдельный звонок, общие routing-поля применяются ко всем файлам. Допустимые HTTP-расширения: `.mp3`, `.wav`, `.m4a`, `.ogg`, `.webm`; максимальная длительность декодированного аудио — **30 минут**, проверяется worker асинхронно.

```powershell
# Default mixed; call.wav должен существовать.
curl.exe --fail-with-body -sS http://127.0.0.1:8000/api/calls -F "file=@call.wav"
# Только для проверенных независимых каналов и известной левой роли:
curl.exe --fail-with-body -sS http://127.0.0.1:8000/api/calls -F "file=@call-stereo.wav" -F "transcript_mode=separate" -F "left_role=operator"
```

Звонок дополнен `transcript_mode`, `left_role`, `block1_status`; у старых/демо-записей без строки транскрибации они могут быть `null`. Непустой ручной `transcript` при загрузке имеет приоритет над ASR и не ставится в очередь; `PUT .../transcript` также делает старый результат и запоздалую запись worker неактуальными.

| `block1_status` | Обычные `processing_status` / `processing_stage` |
| --- | --- |
| `awaiting` | `needs_transcription` / `awaiting_asr`: backend отсутствует или enqueue не удался; аудио сохранено. |
| `queued`, `processing` | Одноимённый статус / `transcription` для mixed или `block1_asr` для separate. |
| `ready` | `analysis_ready` / `block1_ready`: результат сохранён, не гарантия качества. |
| `manual`, `legacy` | `analysis_ready` / `manual_transcript` либо `awaiting_speaker_and_emotion_models`; rich-результат недоступен. |
| `failed` | `failed` / `error`; ограниченное описание в `processing_error`. |

`GET /api/calls/{call_id}/block1` → **200**, сам сохранённый объект без обёртки: `version="block1-v1"`, `mode`, `duration_ms`, `sample_rate=16000`, `source_channels`, `role_label_version`, `utterances`, `warnings`. Только актуальный `ready` с payload доступен; неизвестный звонок или queued/failed/manual/legacy/отсутствующий результат → **404**, не пустой успешный транскрипт.

- Реплика: `speaker_id`, `role`, `text`, `start_ms`, `end_ms`, `timing_status`, `sentences`; внутри `sentences` — исходный текст ASR/его фрагмент и `words` с текстом, временем, `char_start`, `char_end`, `timing_status`. Это не гарантия лингвистических границ предложений. Смещения символов — полуоткрытые индексы Python Unicode в `sentence.text`, не байты/UTF-16.
- Время — целые миллисекунды от начала **исходной записи**, без вырезания тишины. У измеренного слова `0 <= start_ms < end_ms <= duration_ms`. Если время отсутствует/невалидно, обе границы — **`null`**, `timing_status="unavailable"`; текст сохраняется, время не интерполируется и не заменяется нулём.
- У слова статус `available|unavailable`; у реплики — `available|partial|unavailable`. При `partial` границы охватывают только измеренные слова, а не обязательно весь текст. При полном отсутствии времени границы `null`. Доступный rich payload может содержать неизвестные роли и неполные таймкоды; верхнеуровневого статуса качества `partial` нет.
- `speaker_id` — канал/анонимный голос, не бизнес-роль. `role=operator|customer|unknown`; **`unknown` не равен `null`**. Обычные `segments` получают реплики с числовыми границами, включая частично timed, но не полностью untimed; слово/статус времени теряются в этой проекции. `customer` преобразуется в `client`, эмоция — `unknown`, `emotion_confidence` и `asr_confidence` — `null`.

Без backend/Redis загрузка может вернуть 201 с `awaiting`, а ошибка модели/медиа после enqueue отражается асинхронно. Публичного ASR retry/cancel нет; запуск worker не подбирает ожидающие записи автоматически. Можно добавить ручной текст или повторно загрузить запись как новый звонок. `reanalyze` не запускает ASR; успешное сохранение ASR само не пересоздаёт замечания/выжимку.

Прямой Python-интерфейс: `core.block1.transcribe_audio(source: pathlib.Path, mode="mixed", left_role="unknown") -> dict`, ошибка — `Block1Error`, без записи в БД. Он принимает локальный обычный файл до **256 MiB**, один аудиопоток, 1–2 канала, до **30 минут**; HTTP-лимит 100 MiB строже. В отличие от HTTP, известный `left_role` в mixed игнорируется с warning. Только локальные модели/CUDA, без скачивания и CPU fallback.

См. [BLOCK1_EVALUATION.md](ML/BLOCK1_EVALUATION.md): качество InfoBayAI без ручного эталона не установлено. Калибровочный probe **v1.1** — отдельный эксперимент, не формат этого API; его времена относятся к отрывку. [Архитектура](ARCHITECTURE.md) описывает сохранение и ограничения.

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

Невалидные данные дают HTTP 422, неизвестный звонок/эпизод — 404. Файл неподдерживаемого типа — 415, файл больше лимита — 413. Неверный routing, отсутствие файла и текста или batch вне 1–30 файлов — 400; ошибка сохранения аудио — 503.
