# Контракт API текущего checkout

Источник — код ветки `dima_a1_final`, включая рабочие изменения: `api/main.py`, `api/recordings.py`, `api/workspace.py`, `core/workspace_store.py` и `core/workspace_chat.py`. Ниже описано поведение исходников, **не результат runtime-проверки**. Проектный `FINAL_SPEC.md` не заменяет реализацию; существенные расхождения перечислены отдельно. Запуск и ограничения проверки — [FINAL_RUN.md](FINAL_RUN.md).

## Базовые маршруты

- `GET /health` → `{"status":"ok","bot_enabled":false}` (значение `bot_enabled` зависит от polling-задачи). Маршрут не проверяет S3, PostgreSQL, очередь, модели или B4/B5.
- `POST /api/predict` с `{"text":"пример"}` → `{"result":"пример"}`: `core/engine.py` остаётся echo, это не workspace pipeline.

## Сессия и границы идентичности

| Метод и путь | Контракт |
| --- | --- |
| `GET /api/calls/access` | `{configured, unlocked, publicAvailable}` без записей. `configured` требует четыре S3-настройки и `RECORDINGS_ACCESS_TOKEN` длиной не менее 24 символов. Это проверка наличия конфигурации, не доступности S3. |
| `POST /api/calls/session` | JSON `{code}` (1..512 символов). Совпадение с общим кодом → HTTP 200 и состояние доступа; неверный код → 401; нет конфигурации → 503. |

Cookie `skynet_recordings` подписана HMAC, действует 12 часов, имеет `HttpOnly`, `SameSite=Strict`, `Path=/api/calls`; `Secure` включён при `APP_ENV=production` или HTTPS. Cookie содержит срок и подпись, **не пользователя или роль**. Персонального входа, назначения полномочий по оператору и маршрута logout здесь нет. Общая сессия открывает все частные workspace, а не только папку указанного оператора. Смена серверного кода делает прежние подписи недействительными.

Три ID из `PUBLIC_RECORDING_IDS` в `api/recordings.py` доступны анонимно только для журнала/карточки/аудио и только при настроенном бакете `team-datasets`; отсутствующие объекты пропускаются в публичном списке. Публичность аудио **не** открывает чат, папки, решения или результат workspace. Все workspace-маршруты проверяют частную сессию до разбора тела запроса, даже для публичного ID. Успешные ответы журнала и ответы workspace имеют `Cache-Control: private, no-store`.

## Журнал и загрузка

| Метод и путь | Контракт |
| --- | --- |
| `GET /api/calls?cursor=…` | Без сессии — только allowlist и `cursor:null`; анонимный запрос с cursor требует доступа. С сессией — одна S3-страница `MaxKeys=50`, `{records,cursor}`. Неподходящие ключи отфильтровываются, поэтому записей может быть меньше 50. Cursor непрозрачный, до 2048 символов. |
| `POST /api/calls` | Частный raw upload `audio/mpeg`, не multipart. До `30 * 1024 * 1024` байт. HTTP 201 возвращает descriptor, не готовый анализ. |
| `GET /api/calls/{id}` | Один descriptor. Некорректный ID/отсутствующий объект → 404. |
| `GET /api/calls/{id}/audio` | MP3 с `Accept-Ranges: bytes`; один `Range: bytes=start-end`, `start-` или `-suffix` → 206 при ответе S3 с ContentRange. Несколько/невалидный/невозможный диапазон → 416. Без Range → 200. |

Descriptor содержит `id`, `title`, `fileName`, `date`, `duration`, `audio`, `converted`, `analysis:{status:"unavailable"}`. Поле `analysis` этого старого маршрута не отражает очередь/успешный workspace. `date` берётся из S3 LastModified, `duration` — из метаданных загрузки, а не проверки декодером. `audio` — same-origin `/api/calls/{id}/audio`; S3 URL/ключи и оператор в descriptor не выдаются.

Заголовки upload:

| Заголовок | Проверка/смысл |
| --- | --- |
| `X-Recording-Name` | Обязателен, до 1200 символов в заголовке, URL-кодированное имя `.mp3`. Сервер убирает путь и ограничивает основу 160 символами. |
| `X-Recording-Duration` | Обязательное конечное число >0, секунды. Не подтверждает реальную длительность файла. |
| `X-Recording-Converted` | Необязательный bool, по умолчанию false; отметка браузерной конвертации. WAV сервер не принимает. |
| `X-Operator-Id`, `X-Operator-Name` | Либо оба отсутствуют (старый клиент, без назначения), либо оба корректны. ID: ASCII `[A-Za-z0-9_-]{1,64}`, без пробелов. Имя URL-кодировано, после декодирования/trim 1..120 символов, без управляющих символов. Частичная/пустая/неправильно кодированная пара → 422. |

MP3 проверяется по первым четырём байтам (ID3 или frame sync), не полноценным декодированием. Неверный media type → 415, расширение/сигнатура/длительность → 422, превышение размера → 413. Исходник остаётся по ключу `skynet-ai-hack/raw/recordings/{id}.mp3`; ID соответствует `[0-9]{13}-[0-9a-f]{32}`.

### Образец: сессия и assigned upload

Ниже спецификация запросов, не журнал выполненных обращений. `<…>` заменяются вызывающим; секрет не помещают в URL или отчёт. Cookie обрабатывает браузер/приватный HTTP-клиент.

```http
POST /api/calls/session
Content-Type: application/json

{"code":"<общий код из защищённой настройки>"}
```

```http
POST /api/calls
Cookie: skynet_recordings=<выданная сервером cookie>
Content-Type: audio/mpeg
X-Recording-Name: specimen.mp3
X-Recording-Duration: 12
X-Recording-Converted: false
X-Operator-Id: operator-001
X-Operator-Name: %D0%98%D0%B2%D0%B0%D0%BD

<исходные бинарные байты MP3, не JSON/base64>
```

При назначении сервер сохраняет encoded имя, ID и текущий `BLOCK5_SNAPSHOT_ID` в частных S3 metadata, затем регистрирует запись в PostgreSQL и ставит начальный ASR в очередь один раз. Без заголовков оператора upload не требует PostgreSQL и автоматически обработку не ставит.

**S3 и SQL не образуют общую транзакцию.** Если S3 PUT прошёл, а SQL-регистрация нет, ответ 503, но MP3 может уже существовать. Повтор upload создаёт другой ID; идемпотентности/dedup по хешу у raw upload нет. Частный `GET /{id}/workspace` для известного сохранённого ID восстанавливает назначение из metadata и начальную задачу без второго MP3. Список папок сам не сканирует S3 для восстановления; отдельного публичного reindex API нет.

## Папки по стабильному ID

| Метод и путь | Ответ |
| --- | --- |
| `GET /api/calls/workspace/folders` | `{"folders":[{"operatorId":"operator-001","operatorName":"Иван","count":1}]}` |
| `GET /api/calls/workspace/folders/operator-001` | `{"records":[{"id":"<recording-id>","title":"specimen"}]}` |

Оба маршрута частные. Второй проверяет формат operator ID, некорректный → 422; неизвестный корректный ID → пустой массив. Каталог читает назначенные записи из `final_ws.recording` независимо от загруженных браузером S3-страниц и проверяет существование каждого MP3 через HEAD; удалённые объекты не включает. Нет пагинации этого каталога.

Идентичность папки — `operatorId`, **не** отображаемое имя. Два одинаковых имени с разными ID дают две папки. Имя хранится при назначении и в сообщениях как контекст; для одного ID код группировки берёт имя первой встреченной строки (SQL сортирует по recording ID), а не гарантированно «последнее имя». Переименования/переназначения отдельным API нет. Старые неназначенные или неиндексированные записи остаются в обычном S3-журнале; его UI-раздел неназначенных охватывает только уже загруженные страницы.

ID/имя задаёт клиент. Это **атрибуция загрузки, не удостоверение личности** начальника/оператора и не ACL. Поля `operatorId`/`operatorName` у `role:user` не доказывают, что сообщение написал именно этот сотрудник.

## Частный workspace, чат, rerun и ревью

| Метод и путь | Тело / результат |
| --- | --- |
| `GET /api/calls/{id}/workspace` | Проверяет MP3 через S3 HEAD, лениво регистрирует workspace; возвращает envelope ниже. Этот GET может создать SQL-состояние и initial ASR для назначенной записи. |
| `POST /api/calls/{id}/workspace/chat` | `{text,requestId,expectedRevision,stage?}` → envelope. Текст trim 1..4000; stage — одно из `asr`, `emotions`, `analysis`, `summary`, `feedback` либо null/отсутствует. |
| `POST /api/calls/{id}/workspace/decision` | `{findingId,decision,text?,requestId,expectedRevision}` → envelope. Решение — одно из `accept`, `edit`, `reject`; `edit` требует непустой text, до 4000 после trim. findingId trim 1..200. |

Во всех мутациях `requestId` — строка trim 1..100, `expectedRevision` — строго целое >=0 (не bool); лишние поля запрещены. `revision` workspace и `result.version` — разные счётчики. Пример формы envelope до результата:

```json
{
  "revision": 0,
  "messages": [],
  "actions": [{"id":"<action-id>","kind":"rerun","stage":"asr","status":"pending"}],
  "result": null,
  "decisions": []
}
```

Это иллюстрация, не обещание конкретной revision: отдельный worker может уже взять задачу. `messages` упорядочены по SQL ordinal: `{id,role:"user"|"assistant",text,operatorId,operatorName}`; оператор может быть null. `actions` также упорядочены: `{id,kind,stage,status}`. Для rerun статусы `pending|running|succeeded|failed`; ошибка хранится в SQL, но текущий HTTP SELECT **не возвращает** `error`, attempt или lease.

`result` null либо `{version,summary,segments,findings,feedback}` с необязательными метаданными `status`, `stageStatus`, `warnings`, `limitations`, `reviewComplete`, `feedbackReadiness`, `feedbackStatus`. Сегмент содержит `{id,speaker,text,startMs}` и может содержать дополнительные поля, например endMs/words; неизвестное время — null, не синтетический таймкод. Замечание содержит `{id,text,recommendation,segmentIds}` и может иметь дополнительные доказательства. `core/workspace_store.py` проецирует только разрешённые статусы/стадии; warnings/limitations ограничиваются по структуре и размеру, строки с распознанными служебными путями/URL/секретами скрываются. Внутренние outputs/S3-ключи не выдаются. Метаданные старого результата могут отсутствовать: это не означает завершённое ревью. Наличие результата не равно полноте всех ML-блоков.

`decisions`: `{findingId,decision,text,resultVersion}` — история API-решений плюс перенесённые worker решения; для отображения действующего решения клиент учитывает версию и последнее решение. Неизвестное замечание текущего результата → 404. Решения привязаны к версии доказательств. Worker переносит их только при точном равенстве прежних сегментов и findings, поэтому feedback-only rerun может сохранить решения, а новые доказательства не должны молча наследовать их.

`result.feedback` сервер пересобирает из `accept`/`edit` текущей версии; `reject` и ещё не рассмотренные замечания исключены. `edit.text` заменяет рекомендацию; исходное finding не переписывается. Если подтверждённых нет, поле содержит **пустую строку**, не пояснение «ошибок нет». Пояснение о незавершённой/пустой обратной связи может дать чат отдельно — это не сохранённое тело feedback. Непустой человеческий feedback также не означает завершённое ревью всех findings, готовый B7-отчёт или отправленное письмо.

Worker вычисляет `reviewComplete` по **всем** findings текущего анализа (учитывая accept/edit/reject), только при ready analysis без warnings/limitations и pending в report. На вход feedback передаются исходные outputs и все решения, отдельно `approvedFindings` и `reviewComplete`; подготовка B7 отбирает лишь accepted/edited, сохраняет исходный transcript. Допустимые readiness: `not_ready` — проверка не завершена/анализ ограничен; `empty` — завершённый пустой одобренный набор; `awaiting_block7` — есть одобренные замечания, но модели B7 нет; `draft` — непустой черновик, если его вернула стадия. Эти поля относятся к опубликованному манифесту; обычный POST decision пересчитывает human feedback, но сам не запускает стадию и не обновляет readiness манифеста. Для обновления readiness нужен отдельный rerun. Валидатор принимает `not_ready`/`awaiting_block7`/`empty` именно для feedback и только с пустым feedback-текстом, поэтому handoff не блокирует публикацию upstream-результата и не маскируется готовым письмом.

### Образец: обычный чат, уточнение и именованный rerun

После GET подставьте его актуальную `revision` вместо `<R>` (числом), уникальный requestId — для каждого нового действия:

```http
POST /api/calls/<id>/workspace/chat
Content-Type: application/json
Cookie: skynet_recordings=<cookie>

{"text":"Какие замечания есть в результате?","requestId":"specimen-chat-001","expectedRevision":<R>}
```

Это детерминированный ответ по последнему результату, не универсальный LLM-чат. Запрос «Перезапусти» без этапа сохраняет уточняющий вопрос; после reload можно ответить «Суммаризацию». Для однозначного запуска:

```json
{"text":"Перезапусти суммаризацию","stage":"summary","requestId":"specimen-rerun-001","expectedRevision":<R>}
```

Нового HTTP `/rerun` нет: rerun ставится через chat. Ответ о постановке и `pending` не означают исполнение. Очередь обрабатывает отдельный `pipelines.workspace_worker`. Порядок `asr → emotions → analysis → summary → feedback`: именованный этап переиспользует предыдущие и запускает зависимые после него. Если готового результата ещё нет, выполнение начинается с ASR независимо от запрошенного этапа. Неудача оставляет последний успешный результат.

Пример решения (подставить ID из текущего result и свежую revision):

```json
{"findingId":"<finding-id>","decision":"edit","text":"Сообщать цену до уточнения дополнительных услуг.","requestId":"specimen-review-001","expectedRevision":<R>}
```

### Конкуренция и повтор

SQL блокирует строку конкретной записи. Успешная новая мутация увеличивает revision один раз атомарно с сообщениями/действиями/решениями. Claim, публикация и фиксация ошибки worker также увеличивают revision; между GET и POST возможен 409.

Ключ повторов общий для обоих POST в пределах одного recording ID. Точный повтор того же разобранного тела и операции (включая прежнюю expectedRevision) не повторяет эффект и возвращает **текущее** состояние; проверка requestId идёт до проверки revision. Другие операция/поля с прежним requestId → 409. Новый requestId со старой revision → 409. При неопределённом сетевом/5xx исходе повторяют тот же запрос; при 409 перечитывают workspace и осознанно создают новое действие, а не автоматически обновляют revision.

## Предложения политики и внутренние сервисы

«Добавь правило: учитывать ответ о цене в последующих репликах» может создать локальное предложение, без деталей — вопрос. Текущее wire-значение `kind:"policy"`, `stage:"policy"`, `status:"pending"`. Текст предложения хранится отдельно в таблице `final_ws.policy_proposal`. Worker выбирает только `kind='rerun'` и не отправляет предложения B4. Принятая запись не меняет глобальный промпт.

`PolicyClient` — только серверная HTTP-обёртка: `GET /policy/current`, `POST /policy/check`, `POST /policy/feedback`. Analysis без editor token закрепляет пару `policy_version`/`policy_prompt` перед первым обращением B3 и проверяет по этой паре. Feedback требует отдельного серверного editor bearer; общая browser cookie не даёт это полномочие. Клиент не следует редиректам и не повторяет запросы; 409 — конфликт версии, техническая недоступность не равна `insufficient` и не является нарушением политики.

Сервер B4 теперь поставляется отдельно: factory `core.block4.app:app_from_env` (`--factory`), файловое хранилище `BLOCK4_POLICY_DIR`, проверка через RouterAI. `/policy/feedback` с `BLOCK4_EDITOR_TOKEN` действительно может опубликовать новую версию и возвращает `{changed,policy_version,policy_prompt}`; `changed:false` — no-op, не публикация изменения. Это внутренний endpoint, не browser API; совместное наличие клиента и сервера не подключает предложения workspace к публикации.

**Trusted approval/outbox dispatch с исходным звонком, finding, комментарием, исходной версией политики и подтверждением B4 в этом checkout не реализован.** Наличие `PolicyClient.feedback()` не означает его выполнение из очереди. После неоднозначного timeout публикации нельзя делать автоматический replay; для stale base требуется новое решение. Маршрута публикации/отправки почты в workspace API нет.

B5 — отдельный ASGI app `core.block5.api:app`, `POST /fact`: принимает `claim`, `quote`, диапазоны `spans`, `conditions` со значениями/источниками и `snapshot_id` — 64 lowercase hex символа content SHA256 (`core/block5/schemas.py`). Читает `${BLOCK5_SNAPSHOT_DIR}/{snapshot_id}.md`, сверяет SHA исходных байтов и evidence-блоки, затем обращается к RouterAI. Ответ содержит `verdict:yes|no|unknown`, `reason`, `snapshot_id`; для yes/no также `source` с проверенной дословной цитатой из evidence-блока. Snapshot закрепляется при enqueue; это не числовой ID PostgreSQL-каталога. B6 optional lookup использует **другой протокол** `catalogue_query` и положительный десятичный `BLOCK6_SNAPSHOT_ID`; сервер B5 этот body не принимает. Автоматически подменять один другим нельзя. Команды запуска — [FINAL_RUN.md](FINAL_RUN.md); подробности — [архитектура](ARCHITECTURE.md).

## Ошибки и пределы заявлений

- Workspace ошибки: 401 без сессии при настроенном доступе, 503 без конфигурации/при недоступности backend, 404 при отсутствии MP3/finding, 409 конфликт, 422 неверное тело/оператор. Валидационные ошибки workspace не отражают исходные тело/идентичность: `{"detail":"Некорректный запрос рабочей области."}`. Прочие неожиданные workspace ошибки обезличены до 503.
- Старый recording API преобразует S3 not-found в 404, invalid-range в 416, остальные SDK-ошибки в 502; это отличается от workspace 503.
- B2 сейчас возвращает partial без эмоций. B7 — только подготовка входа; валидные feedback handoff-статусы `awaiting_block7`/`not_ready` с пустым текстом допускаются и публикуются с отдельной readiness, не как готовое письмо. Action succeeded и непустой обычный строковый ответ сами по себе не доказывают live inference или качество моделей; mocks/offline gate не заменяют live gate.
- Нет обещания, что модели правильно разбирают поздний ответ о цене или подтверждение адреса внутри вопроса. API позволяет начальнику принять/исправить/отклонить замечание и исключить отклонённое из feedback; качество реального inference требует отдельного разрешённого live-теста.
