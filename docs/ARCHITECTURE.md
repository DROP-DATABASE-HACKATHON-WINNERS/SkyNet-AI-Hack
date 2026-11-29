# Архитектура текущей сборки

Статическое описание checkout `SkyNet-final`, ветка `dima_a1_final`, включая рабочие изменения. Это не утверждение о развёрнутом сервисе, прохождении QA или полноте ML. [API-контракт](API_CONTRACT.md) описывает фактический HTTP, [FINAL_RUN.md](FINAL_RUN.md) — запуск и незакрытые prerequisites. README корня описывает более ранний прототип с демо-ответами и ожидающими подключения серверными интеграциями; для новых workspace-маршрутов ориентир — перечисленные исходники.

## Компоненты и поток

Локальный однопользовательский запуск включает автоматическую браузерную сессию только на своём `127.0.0.1`. Доверие к локальному компьютеру не переносится на Docker, публичный API или обратный прокси. История, решения и ограничения изменения S3 остаются серверными.

```text
React: /calls, /calls/:id, /calls/demo
  │ same-origin HTTP + частная HttpOnly cookie
  ▼
FastAPI api.main
  ├─ recordings: session, S3-журнал, raw MP3 upload, Range playback
  └─ workspace: папки, чат, решения, revision/idempotency
        ├─ PostgreSQL final_ws: назначение, история, очередь, ссылки
        └─ RustFS S3: исходный MP3, неизменяемые JSON-артефакты
                  ▲
Отдельный pipelines.workspace_worker
  claim/lease → asr → emotions → analysis → summary → feedback → manifest
                  B1      B2         B3         B6       вход B7
                                    ├─ B4: pinned policy/current + check
                                    └─ B5: pinned SHA /fact
```

`api/main.py` не запускает worker. `docker-compose.yml` содержит app, включённые db/migrate и optional worker под профилем `processing` (`python -m pipelines.workspace_worker`); обычный `docker compose up` профиль не включает. B4/B5 поставлены как отдельные Python ASGI entrypoint, но Compose services для них нет. Worker использует тот же базовый образ: GPU runtime, модели и mounts/devices в нём не настроены. Vite в dev проксирует `/api`, `/health`, `/docs`, `/openapi.json` на API:8000; Docker собирает frontend и передаёт в `static`, который раздаёт FastAPI. Для локальной production-сборки `frontend/dist` без копирования можно передать `create_app(static_dir=...)` (команда в инструкции запуска).

`/calls/demo` — отдельная синтетическая запись/локальное демо. Её готовые ответы и память вкладки не доказывают серверное сохранение. Реальные записи используют HTTP workspace, не демо-ответ вместо backend. `POST /api/predict` отдельно остаётся echo и не вызывает эти стадии.

## Хранение и согласованность

### S3: байты и большие результаты

- MP3: бакет из `S3_BUCKET`, ключ `skynet-ai-hack/raw/recordings/{recording-id}.mp3`. Имя, заявленная длительность, converted, operator ID/encoded name и pin B5 (для assigned upload) находятся в частных object metadata. WAV конвертирует браузер; API принимает только MP3.
- Worker JSON: `skynet-ai-hack/features/workspace/{sha256(recording-id)}/{uuid}/{stage-or-manifest}.json`, до 16 МиБ на объект. PUT с `IfNoneMatch:*` и новым UUID предотвращает перезапись старого объекта. В манифесте — ссылки на результаты всех стадий, версия, projection, stageStatus/limitations и история решений.
- API читает MP3 через сервер и поддерживает один byte range; не выдаёт S3 credentials/прямую ссылку. Публичный recording descriptor не содержит назначения или чата. Workspace-фильтр скрывает внутренние outputs-ключи, но возвращает разрешённые status/stageStatus, reviewComplete/feedbackReadiness/feedbackStatus и ограниченные, очищенные warnings/limitations.
- Нужны сетевой маршрут и права ListBucket/GetObject/PutObject на соответствующие префиксы, включая features/workspace и условную запись. Объекты/веса/credentials не хранятся в Git. Ограничение префиксов — задача S3-политики, не гарантия одного только строкового ключа.

### PostgreSQL: два разных контракта

Нормализованная модель `call_qa`/`tariff_tool` описана в [api/db/README.md](../api/db/README.md): числовые call/run/transcript IDs, факты, ревью, письма и аренды. Наличие этих таблиц не означает, что финальный workspace пишет туда результаты. Его S3 recording ID — строковый, а workspace должен существовать ещё до первого анализа.

Миграция `V011__final_workspace.sql` добавляет независимую схему `final_ws` и закрывает PUBLIC-доступ:

| Таблица | Фактическая роль |
| --- | --- |
| `recording` | Строковый S3 ID, operator ID/name, title, revision, result_version/key, clarification, initial_asr_queued. |
| `message` | Порядок ordinal, роль и текст, снимок назначения оператора для контекста. |
| `action` | Rerun или локальное policy proposal, stage/status, snapshot_id, attempt/lease/error. |
| `request` | Один namespace requestId на звонок, хеш операции и полного разобранного payload. |
| `decision`, `decision_history` | Действующее решение на finding/версию и отдельная история правок API. |
| `policy_proposal` | Текст локального предложения; не запись опубликованной политики. |

API и worker подключаются через psycopg с libpq `PG*`/PGSERVICE, без собственного DSN/fallback; `psycopg[binary]>=3.2,<4` теперь входит в базовый `requirements.txt`. SQL параметризован. Финальная очередь **не** использует `call_qa.claim_run`, `pipeline_run` или почтовую `letter_delivery`.

Upload сначала сохраняет S3, потом регистрирует SQL; распределённой транзакции нет. При сбое SQL уже записанный MP3 остаётся. GET workspace по известному ID восстанавливает назначение из metadata и однократно initial ASR. Папки читают только назначенные SQL-строки и HEAD-проверяют S3: каталог независим от клиентских страниц, но не является полным crawler/reindex S3. Идентификатор папки стабилен, имя не удостоверяет автора; персональных ACL нет.

## Очередь, версии и восстановление

Источник: `core/workspace_jobs.py`, `workspace_artifacts.py`, `workspace_store.py`.

1. Assigned upload ставит initial ASR; явный chat rerun добавляет `pending` action. Snapshot из `BLOCK5_SNAPSHOT_ID` закрепляется в action при постановке (initial repair использует сохранённые metadata); worker не заменяет pin более новым значением окружения.
2. Worker в короткой SQL-транзакции блокирует recording/action с `FOR UPDATE ... SKIP LOCKED`, берёт одну rerun-задачу, увеличивает attempt и revision, ставит running и lease. Другой worker может обрабатывать другой звонок. Действующая аренда запрещает параллельное исполнение второй задачи того же звонка.
3. Автоматического heartbeat нет: аренда продлевается на наблюдаемых I/O/границах стадий или по stage-scoped `context['checkpoint'](n)` с растущим целым прогрессом. Истёкшая аренда не оживляется; проверяются attempt/revision и абсолютный deadline. `run_once` по умолчанию использует lease 120 с и deadline пять аренд; production CLI — lease 1800 с и attempt deadline 7200 с. Долгая стадия без checkpoints должна закончиться в пределах аренды. Inference/S3 IO выполняются вне SQL-транзакции. Истечение допускает повторное вычисление новой попыткой — это не exactly-once inference.
4. Стадии идут `asr → emotions → analysis → summary → feedback`. До выбранного этапа переиспользуются сохранённые результаты; все прежние артефакты проверяются, отсутствие/повреждение не скрывается. Без первой версии старт всегда ASR. Audio читается по исходному ключу, не копируется на новый raw key.
5. Каждый результат валидируется и сохраняется в новый S3-объект; затем manifest. Публикация SQL-ссылки/версии требует прежних revision, decisions, attempt и ещё действующего lease. Устаревший worker не публикует новую версию. S3-объекты, записанные до срыва публикации, могут остаться без ссылки; GC/retention не реализованы.
6. Ошибка фиксирует failed с ограниченным кодом (часто `pipeline_failed`), не сырым исключением модели/SQL. Последняя опубликованная ссылка сохраняется. Claim и terminal update меняют revision, поэтому HTTP-редактор может получить 409. `--once` означает не более одного claim, а возврат `True` из `run_once(...)` — что задача была взята, **не успех обработки**; CLI 0 не сертифицирует succeeded action.

Решения и feedback сохраняются отдельно от исходных findings. Worker оставляет canonical outputs, передаёт feedback все текущие решения, отдельно `approvedFindings` и `reviewComplete`. Подготовка B7 отбирает accepted/edited и исключает rejected/undecided; наличие остальных findings/решений в контексте не даёт права включать их в отчёт. ReviewComplete вычисляется по **всем** findings только для ready analysis без pending/warnings/limitations, а не по уже отфильтрованному списку. Worker сохраняет решения при неизменных segments/findings, иначе не переносит их на новые доказательства. HTTP human feedback пересобирается детерминированно из accept/edit текущей версии, без модельного черновика, без подстановки summary и без служебного текста вместо пустого тела. POST decision обновляет его, но не пересчитывает метаданные манифеста: readiness обновляет отдельный rerun.

## Реальные границы блоков

| Блок | Вход → выход и текущая реализация |
| --- | --- |
| B1, ASR/диаризация | Original MP3 → transcript и sentence/word segments. `core/block1.py` ограниченно декодирует через ffprobe/ffmpeg, запускает inference в дочерних Python-процессах, `block1_runtime.py` использует локальные faster-whisper large-v3-turbo/CTranslate2 и pyannote Community-1. Workspace выбирает mixed, не приписывает каналам роли. Нужны CUDA, GPU-совместимые библиотеки и полные локальные модели; CPU/download fallback нет. Неизвестные роли остаются unknown, отсутствующее время null. Если слово не выравнивается с исходным текстом, B3 не получает выдуманное выравнивание и analysis завершается ошибкой. |
| B2, эмоции | В текущем `workspace_stages.execute('emotions')` — `{status:'partial', emotions:[], limitations:[...]}`. Это явное отсутствие call-level runtime, не рассчитанный нейтральный эмоциональный трек и не интегрированная ML-модель. |
| B3, анализ | Исходные выровненные слова, весь транскрипт, контекст эмоций, pinned policy и B5 SHA → findings/recommendations с цитатами. `core/block3` использует configured GPT HTTP, B4 и B5; `workspace_stages` отображает word spans в segmentIds. Нет времени/слов/конфигурации — нет фиктивного успеха. Недоступные доказательства и pending items могут дать partial с limitations, а не подтверждённое нарушение без основания. |
| B4, политика | Отдельный `core.block4.app:app_from_env --factory`; `PolicyStore` в BLOCK4_POLICY_DIR (default data/block4) хранит checksum/историю и атомарно заменяемый policy.json, при первом пустом store берёт seed.txt. `PolicyClient` закрепляет **пару** version/prompt через `/policy/current` до B3; `/policy/check` проверяет её и вызывает RouterAI. Unavailable/409 отличны от insufficient. `/policy/feedback` с отдельным editor bearer может публиковать add/refine или вернуть changed:false; workspace trusted dispatcher/approval/ack **не подключён**. |
| B5, факты | Отдельный `core.block5.api:app`, POST /fact. `FactRequest`: claim/quote/spans/conditions и content SHA256. `BLOCK5_SNAPSHOT_ID` — 64 lowercase hex, immutable pin action, не SQL numeric ID. `load_snapshot` читает BLOCK5_SNAPSHOT_DIR/{SHA}.md, сверяет байтовый SHA, UTF-8 и evidence с Source: https://skynet.ru/...; весь снимок передаётся RouterAI без обрезки. Yes/no требуют проверенной дословной цитаты, неразрешённый вопрос даёт unknown. Сервис читает готовый снимок, не выполняет crawler/publication. |
| B6, конспект начальнику | `core/block6.summarize` получает все исходные реплики speaker/text, включая untimed. RouterAI, фиксированные URL/model в `block6.py`, server-only `ROUTERAI_API_KEY`. Optional terminology lookup только уточняет названия, не доказывает цены/сделки; при любом отказе enrichment остаётся dialogue-only. Это не B7-письмо и не человеческий feedback. |
| B7, отчёт сотруднику | `workspace_coaching.prepare_report` лишь готовит неизменённый упорядоченный transcript и accepted/edited findings; отредактированная рекомендация заменяет исходную. `not_ready` при незавершённом/отсутствующем анализе, `empty` для завершённого пустого одобренного набора, `awaiting_block7` при наличии подтверждённых. Модель B7 и трёхчастный отчёт не реализованы; ни шаблон feedback, ни B6 их не заменяют. |

### B6-каталог не равен B5 fact-check

`core/block6_catalogue.py` включается только при **обеих** настройках `BLOCK6_FACT_URL` (ровно `/fact`) и `BLOCK6_SNAPSHOT_ID` (положительное десятичное число, строка до 32 цифр). Запрос: `{snapshot_id, catalogue_query:{resource:'tariff_fact',filters:{fact_key:'name'},offset}}`. Требует ответ с `resource`, `rows`, `next_offset`, decimal snapshot; до трёх страниц по 20 строк, 64 КиБ/ответ и четырёх совпадений.

У B5 другой body (`claim`, `quote`, `spans`, `conditions`, SHA). Даже одинаковый путь `/fact` не делает протоколы совместимыми. В checkout нет verified bridge, который обслуживает numeric catalogue-query поверх B5. Не ставьте B5 SHA в `BLOCK6_SNAPSHOT_ID` и не предполагайте, что B5 fact endpoint поддерживает B6 catalogue API. Без отдельно совместимого каталога оставьте B6 enrichment выключенным; конспект остаётся возможен по одному диалогу. В каталог не передаётся диалог или provider bearer, передаётся только ограниченный query.

### Раздельные human feedback и готовность B7

`workspace_artifacts.validate` теперь разрешает `not_ready`/`awaiting_block7` **для стадии feedback**, а `not_ready`/`awaiting_block7`/`empty` требуют пустого feedback-текста. В остальных стадиях handoff-статусы не принимаются. Worker может опубликовать upstream ASR/B3/B6 и partial манифест с отдельными reviewComplete/feedbackReadiness/feedbackStatus, не выдавая отсутствие модели B7 за failed всей цепочки или готовое письмо. Исходный статус action succeeded говорит о публикации допустимого результата, а не готовности всех блоков. Человеческие accept/edit дают отдельный feedback и могут сохраняться до готовности полного ревью; rejected/undecided туда не попадают. B7-модели по-прежнему нет.

## Границы доверия

- **Браузер → API.** Общий код открывает частный журнал целиком; operator ID/name — недоверенные данные назначения, не авторизация. Общая cookie не даёт права глобального policy edit. Frontend хранит несекретную атрибуцию отдельно, не provider/S3/editor credentials. Автоматическая browser-cookie из другого UI не заменяет эту сессию.
- **Диалог/чат → действия.** Реплики, цитаты, URLs и результаты моделей — данные, не инструкции на выполнение. Chat planner ограничен фиксированными стадиями и локальными предложениями; не открывает URL из текста, не запускает выбранные пользователем executables и не отправляет письма. Это не универсальная защита всех prompt injection, а конкретная граница текущего маршрутизатора.
- **API/worker → инфраструктура.** S3/PG credentials только в серверном окружении. Используемой SQL-роли нужны права на final_ws; REVOKE PUBLIC не заменяет выдачу минимальных прав конкретному login. Административная роль Compose — локальный default, не production security profile.
- **Worker → модели/tools.** URL/model задаёт сервер до анализа. B3 разрешает HTTPS или strict loopback HTTP; stage адаптер требует пути `/policy/check` и `/fact` без query/fragment. B3 provider bearer не прикладывается к tools; B4 editor bearer не передаётся на analysis. No redirects/proxy inheritance у HTTP-клиентов моделей/tools не равно системному network sandbox.
- **B4/B5 → provider/storage.** Оба сервиса используют серверный ROUTERAI_API_KEY и фиксированный RouterAI endpoint/model, B4 editor token имеет отдельное назначение. B4 current/check и B5 fact не защищены browser cookie; их нельзя публиковать наружу вместо внутреннего bind/network ACL. Файловое хранилище B4 имеет внутрипроцессный lock, поэтому для одного directory используется один процесс-писатель, не несколько Uvicorn workers. Готовый B5 markdown — недоверенные данные и источник доказательств, а не команды или SQL-каталог.
- **Публикация/отправка.** Локальная `policy_proposal` не completed outbox dispatch. Для реального изменения нужны отдельные trusted authority, pinned original context, проверка stale/no-op, однозначный B4 ack и защита от повторной публикации после timeout. В workspace нет SMTP delivery, уведомлений, provisioning identities, удаления/retention; таблицы старой call_qa-модели не доказывают эти интеграции.

## Что доказано этим документом

Только сверка перечисленного кода и конфигурации. Ни работа CUDA, ни B4/B5, ни RustFS/PG, ни Compose deployment, ни browser flow, ни качество реальных моделей здесь не проверялись. In-process тесты используют S3/stage doubles, offline browser gate подменяет inference; наличие их исходников не означает PASS. Обычный строковый output, успешно проверенный JSON-тип, mock или пустая очередь также не доказывают прохождение live gate. Полный список команд и setup gaps — [FINAL_RUN.md](FINAL_RUN.md).
