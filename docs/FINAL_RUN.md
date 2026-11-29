# Локальный запуск и проверка финального workspace

Инструкция по исходникам `SkyNet-final` / `dima_a1_final`, включая рабочие изменения. **Из QA ниже выполнен только целевой `test_automatic_report.py`; результат указан в §7.** Команды запуска/установки, реальный S3, платный inference, продуктовые миграции и browser/live QA здесь не выполнялись и требуют отдельного разрешённого запуска. Наличие команды/теста не является PASS. Контракты: [API_CONTRACT.md](API_CONTRACT.md), [ARCHITECTURE.md](ARCHITECTURE.md).

## 1. Окружения и процессы

Выполняйте команды из корня этого checkout, если явно не указан `frontend`. Для PowerShell используйте `&` перед путём executable; не полагайтесь на глобальный `python`, PATH или активацию чужого venv.

| Процесс | Что нужно |
| --- | --- |
| PostgreSQL + Flyway | Compose v2.24+, Docker daemon; `api/db/compose.yaml` задаёт PostgreSQL 17 и миграции всех локальных V*.sql, включая V011/final_ws. |
| API | Отдельный Python 3.11, `requirements.txt` (включая psycopg[binary]), PG* и S3 настройки, общий код доступа. |
| Frontend | Node по `frontend/package.json`: `^20.19.0` либо `>=22.12.0`; npm dependencies, Vite dev либо production build. |
| Workspace worker | Отдельный процесс либо optional Compose profile `processing`, PG*/S3 и модельные настройки. Обычный `api.main` worker не запускает; локальный release-launcher автоматически поднимает ограниченный upload-supervisor (см. §6). |
| B4/B5 | Отдельные внутренние ASGI-процессы: B4 `core.block4.app:app_from_env --factory`, B5 `core.block5.api:app`, готовые policy/snapshot stores и server-only RouterAI key. Compose services для них нет. Не подменять их API:8000. |
| QA | Отдельный Python executable, disposable PG16, тестовые зависимости; E2E дополнительно pgserver/moto/Playwright/системный Chromium/ffmpeg. Не продуктовая БД и не командный S3. |

`requirements.txt` содержит aiogram, boto3, FastAPI, httpx, Pydantic, `psycopg[binary]>=3.2,<4` и uvicorn, но **не pytest, coverage, Ruff, Pyright, faster-whisper, torch, pyannote.audio или E2E tooling**. Dockerfile устанавливает только базовые runtime requirements, не ffmpeg/CUDA/модели. Optional Compose worker использует тот же образ без GPU devices/model mounts. Поэтому даже включённый профиль `processing` сам по себе не готовый end-to-end ML стенд.

Пример выбора уже подготовленных executable (не команда установки):

```powershell
$AppPython = 'C:\path\to\runtime-venv\Scripts\python.exe'
$WorkerPython = 'C:\path\to\gpu-venv\Scripts\python.exe'
$QaPython = 'C:\Users\ddstu\AppData\Local\Temp\opencode\final-env\Scripts\python.exe'
# Отдельный portable CPython, если именно он используется на машине QA:
$PortablePython = 'C:\path\to\portable-cpython-3.11\python.exe'
```

`C:\path\to\...` — placeholders: замените реальными локальными путями. Путь `$QaPython` взят из `tests/README.md`, не подтверждает наличие пакетов/работоспособность. Его `pyvenv.cfg` указывает CPython 3.11.9 и base home `C:\Users\ddstu\AppData\Local\Programs\Python\Python311`; это **не** обнаруженный portable executable. Реальный путь portable-дистрибутива нужно предоставить отдельно. Он должен иметь собственные нужные site-packages: запуск `$PortablePython` не использует автоматически пакеты `$QaPython`.

Для ручной подготовки runtime (оператором, не в рамках этой правки):

```powershell
& $AppPython -m pip install -r requirements.txt
```

Не переносите GPU-зависимости в API без необходимости; worker может использовать другое подготовленное окружение с теми же исходниками. B1 запускает дочерний inference через `sys.executable`, поэтому именно `$WorkerPython`, а не случайный системный Python, должен видеть GPU-пакеты.

## 2. PostgreSQL и миграции

При наличии Docker из корня, только локальная БД и миграции:

```powershell
docker compose -f api/db/compose.yaml up -d
docker compose -f api/db/compose.yaml logs migrate
```

Compose публикует БД на `127.0.0.1:55432` (внутри сети `db:5432`), БД/user по умолчанию `skynet`; пароль берётся из локальной конфигурации Compose. Не копируйте демонстрационные credentials в production. Flyway default schema `call_qa`; V011 отдельно создаёт `final_ws`. Не редактируйте применённые миграции, не используйте clean/reset. Наличие таблиц не означает прогон worker.

Для API/worker **с хоста** задайте в каждом терминале libpq-настройки своей локальной БД:

```powershell
$env:PGHOST = '127.0.0.1'
$env:PGPORT = '55432'
$env:PGDATABASE = 'skynet'
$env:PGUSER = 'skynet'
# PGPASSWORD/PGSERVICE передать защищённым способом, не в истории команд/документе.
```

При кастомизации Compose используйте реальные SKYNET_DB_* значения; CLI worker читает именно PG*, а не SKYNET_DB_*. Проверьте отсутствие унаследованных `PGHOSTADDR`/service/passfile, уводящих соединение в другую БД. Отдельная runtime SQL-роль требует прав на final_ws tables/sequences; миграция закрывает PUBLIC и не создаёт application login.

## 3. S3, доступ и секреты

API и worker должны получить одинаковые `S3_ENDPOINT`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`, `S3_BUCKET` из защищённого окружения. Для реального RustFS нужны разрешённый сетевой маршрут (в командной среде Tailscale) и права на raw/recordings и features/workspace. Тестовые загрузки в общий бакет без разрешения запрещены; предпочтителен изолированный S3-совместимый стенд.

`RECORDINGS_ACCESS_TOKEN` — общий код >=24 символов, только для API; `APP_ENV=production` требует HTTPS для Secure cookie (на обычном HTTP cookie не отправится). Для loopback HTTP используйте непроизводственную среду. Не передавайте S3/provider/editor ключи в frontend, URL, логи или chat. Для локальной проверки без внешних сообщений оставьте выключенными `TELEGRAM_BOT_TOKEN`, `NOTIFY_API_KEY`, `S3_ARTIFACT_KEY`; последнее иначе может скачивать артефакт при старте API. Секретные/env-файлы эта документационная правка не создаёт и не читает.

## 4. API и основной UI

Терминал API, из корня, с заранее заданным окружением:

```powershell
& $AppPython -B -m uvicorn api.main:app --host 127.0.0.1 --port 8000
```

В отдельном терминале **из `frontend`**:

```powershell
npm ci --no-audit --no-fund
npm run dev
```

Vite выводит адрес UI и проксирует API на `127.0.0.1:8000`. Для production UI сначала из `frontend` выполните `npm run build`, затем из корня вместо предыдущей API-команды:

```powershell
& $AppPython -B -c "from pathlib import Path; import uvicorn; from api.main import create_app; uvicorn.run(create_app(static_dir=Path('frontend/dist').resolve()), host='127.0.0.1', port=8000)"
```

Это использует предусмотренный `create_app(static_dir=...)`, не копирует build и не создаёт другой backend. Dockerfile уже копирует build в `/app/static`, поэтому контейнеру override не нужен. Для контейнерного app возможен `docker compose up --build -d`: он устанавливает psycopg из requirements и запускает app/db/migrate, но не optional processing worker и не отдельные B4/B5. GPU runtime/модели этим не устанавливаются.

`/health` подтверждает лишь ответ приложения; `/calls/demo` — синтетический UI, не SQL/модельный тест. Для настоящего workspace явно введите код, загрузите разрешённый MP3 с парой operator headers/полей UI и проверяйте action/result раздельно. [Образцы upload/chat/rerun](API_CONTRACT.md#образец-сессия-и-assigned-upload).

## 5. B1 и настройки стадий

### B1: без CPU fallback и автоматического скачивания

`core/block1_runtime.py` требует:

- `ffmpeg` и `ffprobe` в PATH для декодирования в `core/block1.py`;
- установленный `faster-whisper`/CTranslate2, локальный полный large-v3-turbo в `BLOCK1_ASR_DIR`;
- `pyannote.audio` **major 4**, полный локальный Community-1 snapshot в `BLOCK1_DIAR_DIR`;
- CUDA-enabled PyTorch, NVIDIA GPU/driver и совместимые CUDA runtime/cuDNN-библиотеки для выбранных torch/CTranslate2 wheels. ASR использует `device='cuda', compute_type='int8_float16'`, diarization явно проверяет CUDA; CPU fallback нет.

Веса не скачиваются на лету, hub offline/network guard действует внутри B1; snapshot должен включать внутренние зависимости Community-1. Наличие `.bin`/`.safetensors` не доказывает комплектность. Точная совместимая матрица версий torch/CTranslate2/CUDA и GPU image не закреплены в runtime requirements — это оставшийся setup gap, а не повод предлагать произвольную универсальную pip-команду.

```powershell
$env:BLOCK1_ASR_DIR = 'C:\local-models\large-v3-turbo'
$env:BLOCK1_DIAR_DIR = 'C:\local-models\speaker-diarization-community-1'
```

Workspace использует mixed, а не предположение «левый канал — оператор». Неизвестные роли/time остаются unknown/null; B3 использует только проверяемые выровненные слова, пропуски отмечает как partial и не заменяет отсутствующие таймкоды выдуманными.

### B3, B4 и B5: отдельные внутренние процессы

В окружении worker нужны реальные `BLOCK3_GPT_URL`, `BLOCK3_GPT_MODEL` (имя `gpt-...`), `BLOCK3_GPT_KEY`, optional `BLOCK3_TIMEOUT_SECONDS` (default 30). URL — полный chat completions endpoint, не только origin. Оплата/разрешение provider — отдельно от запуска API.

В сборке есть реальные entrypoint B4/B5. Оба запускаются из корня в отдельных терминалах на loopback; базовых Python requirements достаточно для импорта сервисов, но содержательные check/fact вызовы требуют server-only `ROUTERAI_API_KEY` и отдельного разрешения на provider. Запуск процесса не доказывает успешный inference.

Терминал **B4** (заранее задайте окружение именно этого процесса):

```powershell
$env:BLOCK4_POLICY_DIR = 'data/block4'
& $AppPython -B -m uvicorn core.block4.app:app_from_env --factory --host 127.0.0.1 --port 8004 --workers 1
```

Factory создаёт private policy store и `policy.json` с seed из `core/block4/seed.txt` при первом запуске в пустой directory; существующее хранилище проверяется и не должно заменяться вручную. Нужны права записи и постоянное хранение каталога. Lock внутрипроцессный: один процесс-писатель на directory, не несколько Uvicorn workers/реплик. `BLOCK4_EDITOR_TOKEN` задавайте защищённо **только** для разрешённого server-side редактирования; если его нет, `/policy/feedback` отвечает 503, а current/check остаются отдельными маршрутами. Общая сессия workspace не даёт editor-полномочия. В штатном analysis token редактора не передаётся.

Терминал **B5**:

```powershell
$env:BLOCK5_SNAPSHOT_DIR = 'data/block5'
& $AppPython -B -m uvicorn core.block5.api:app --host 127.0.0.1 --port 8005
```

Этот app **читает готовые снимки**, не создаёт их и не скачивает сайт. В указанном каталоге заранее должен находиться разрешённый UTF-8 markdown `{sha256}.md`, где имя — lowercase SHA256 **исходных байтов**, без переименования по numeric catalogue ID. Не менять переносы строк/байты после вычисления хеша. `load_snapshot` проверяет регулярный файл внутри directory, SHA, формат evidence-блоков, предел 2 МиБ и context budget (по умолчанию 200000, с резервом на ответ). Evidence содержит собственные строки `<!-- evidence ID -->`, затем `Source: https://skynet.ru/...`, текст и `<!-- /evidence -->`; один файл известного формата без этих проверок не готовый snapshot. Снимок не включён в базовый образ/репозиторий автоматически. При отсутствии/повреждении — 503, превышении бюджета — 413, а не подтверждение факта.

Маршрутизация **worker** после отдельного запуска B4/B5:

```powershell
$env:BLOCK3_POLICY_URL = 'http://127.0.0.1:8004/policy/check'
$env:BLOCK3_FACT_URL = 'http://127.0.0.1:8005/fact'
# BLOCK5_SNAPSHOT_ID = фактический опубликованный lowercase SHA256, 64 hex.
# Задайте pin в API до upload/enqueue; worker использует snapshotId из action,
# а не подменяет его новым hash из своего окружения. Файл с этим SHA должен видеть B5.
```

B4 обслуживает `GET /policy/current` (version+prompt), `POST /policy/check` по закреплённой паре и отдельный editor-only `/policy/feedback`; B5 — `POST /fact` по `FactRequest` с content SHA. B3 transport допускает HTTP только на loopback: для другого внутреннего адреса требуется HTTPS. Current/check B4 и fact B5 не используют browser cookie; оставляйте сервисы внутренними с network ACL. В контейнере loopback — сам контейнер, а не хост с B4/B5: нужны отдельная разрешённая маршрутизация и подходящие HTTPS endpoints, не простое копирование host URL в worker.

Недоступность сервиса, 409 stale/pin mismatch, `insufficient` B4 и `unknown` B5 не взаимозаменяемы. B4/B5 используют фиксированный RouterAI endpoint и `z-ai/glm-5.3-flash` в своих provider-модулях; B4 задаёт provider darkbloom без fallback, B5 имеет собственные лимиты ответа/deadline. Они не наследуют BLOCK3_GPT_* настройки worker. `PolicyClient.feedback` и действующий B4 endpoint всё ещё не подключают trusted outbox dispatcher автоматически: workspace сохраняет предложение, но не вызывает публикацию. Для разрешённого редактирования B4 нужен отдельный доверенный процесс; `changed:false` не означает новую версию, неоднозначный timeout не разрешает автоматический replay.

### B6, B2 и отдельная готовность B7

B6 нужен серверный `ROUTERAI_API_KEY` в worker; URL/model фиксированы в `core/block6.py`, отдельные BLOCK3 credentials их не заменяют. `core/block6_catalogue.py` поставляется как optional lookup-клиент, не отдельный server entrypoint. `BLOCK6_FACT_URL` + **положительный numeric** `BLOCK6_SNAPSHOT_ID` включают другой `catalogue_query` протокол. Поставленный B5 `/fact` принимает только FactRequest и не является таким bridge: не направляйте B6 lookup на него только из-за одинакового пути, не используйте `BLOCK5_SNAPSHOT_ID` вместо numeric ID. Без отдельно совместимого каталога оставьте обе B6 lookup-настройки незаданными; dialogue-only конспект допускается. Любой отказ lookup убирает enrichment, а не заменяет его выдуманными фактами.

B2 подключён через `core/release_emotions.py` к приватному HTTP-сервису (`BLOCK2_URL`, отдельный `BLOCK2_SERVICE_TOKEN`); неизвестные T/A сохраняют ограничения/partial. В публичных сегментах `emotion:null` не заменяется измеренным нейтральным `0`. Стадия feedback содержит генерацию B7 после полного ревью; handoff not_ready/empty/awaiting_block7 допустим с пустым текстом. До неё `operatorDraft` уже даёт детерминированный **предварительный** текст с источником и действием. На чтении accept/edit/reject меняют draft и подтверждённый-only human feedback, не исходные findings/транскрипт. Для B7 после ревью нужен отдельный rerun feedback; его readiness и артефакт отделены от draft. Копирование текста — для **ручного использования**, не отправка: SMTP/доставки сотруднику здесь нет. Наличие этих путей, handoff или succeeded action не доказывает качество/live-готовность.

## 6. Отдельный worker

### Локальный release: автоматический supervisor новых загрузок

Только для **уже подготовленного и явно разрешённого** private runtime `data/final-server`, из корня этого checkout (команды здесь не исполнялись):

```powershell
$LocalPython = '.\data\final-server\venv\Scripts\python.exe'
& $LocalPython -B .\ops\release_example.py start
& $LocalPython -B .\ops\local_server.py status
# Остановить supervisor и его собственную попытку, сохранив API/PG:
& $LocalPython -B .\ops\local_server.py worker-stop
# Обновить только API, сохраняя уже работающий supervisor/PG/leases:
& $LocalPython -B .\ops\local_server.py restart-api
```

`release_example start` требует ранее выполненной разрешённой подготовки, поднимает B2/B4/B5 и включает release; `local_server start`/`restart` при включённом release тоже автоматически запускают supervisor. `restart-api` не останавливает существующий supervisor, а если его нет — может запустить. `release-disable` выключает допуск загрузок и останавливает supervisor; `local_server stop` останавливает его **до** API/PG. Для foreground-диагностики есть `ops/upload_worker.py foreground` (Ctrl+C останавливает его и собственную попытку); не запускать параллельно фоновому supervisor или обычному CLI worker.

Supervisor выбирает только подтверждённые новые квитанции `auto_process:true`, не сканирует старый S3-журнал; EXAMPLE остаётся ручному `release_example run/retry`. Начальный ASR для marked-upload с SHA ставится один раз и при назначенном операторе, и без него; чтение старого объекта без маркера не запускает обработку. Исполнение ждёт внутренних процессов, но не денежного остатка. Прерванные/running и failed задачи автоматически не перезапускаются: нужно новое явное действие, а не сброс статуса.

**Все локальные денежные ограничения сняты по явному решению пользователя.** Платные стадии по-прежнему идут через `core.glm_budget`, только `z-ai/glm-5.3-flash` / RouterAI / darkbloom без fallback. Общий путь `data/final-server/glm-budget.sqlite3` сохранён для аудита; старые `glm_budget`/`glm_spend` с 20 RUB, halted и незакрытыми receipts — исторические read-only наблюдения, не условия допуска и не текущий расход. Новый `glm_usage_log` — отдельный неблокирующий аудит. `release_example.py status` показывает `glmBudget.enforcement:false`, `cap:null`, `capNanorub:null`, отдельно `historical` и `usageAudit`; audit-схема интроспектируется, ошибки чтения обозначаются `observationError`, а не включают денежный запрет. Счёт/тариф/лимит у провайдера не меняется. Session/action/recording/revision/lease, срок разрешения, модель/endpoint, token/time/output и provenance-защиты сохраняются. Неоднозначный платный POST не повторяется автоматически; прежние failed actions не превращаются в succeeded.

### Явно продолжить последний неуспешный загруженный звонок

После перезапуска обновлённого локального runtime **одна ручная команда** из корня `SkyNet-final` (здесь не выполнялась):

```powershell
& .\data\final-server\venv\Scripts\python.exe -B .\ops\upload_worker.py retry-last --authorize-paid
```

Это не EXAMPLE и не новый upload: выбирается последний по `created_at,id` failed rerun среди подтверждённых локальных upload-квитанций. Нужна собственная квитанция прежнего attempt и тот же pinned snapshot. Команда через обычную cookie-сессию делает `POST /api/calls/{тот-же-recording-id}/workspace/chat`: новый requestId, текущая expectedRevision, `stage:asr`. Создаётся одна новая задача; старый failed action и аудио не изменяются. При pending/running rerun в этом звонке — отказ `existing_action_needs_review`. Исполняет задачу supervisor, а не CLI; команда быстро возвращает фактически перечитанный `status`, actionId/retryOf, `automaticRetry:false`, `persistedResultVerified:false`. `pending` означает очередь, `running` — попытку, `failed` — ошибку; даже `succeeded` здесь не проверка содержимого опубликованного результата.

Точный payload сначала сохраняется в private `upload-retry.json`; потеря ответа POST требует повторить **ту же команду**. Она переигрывает сохранённый requestId/revision, а не автоматически обновляет revision или создаёт ещё одну задачу. Supervisor ждёт `awaiting_retry_receipt`, пока квитанция нового action и связь с прежним не сохранены. Повтор команды для уже pending/running либо завершённого retry без нового failed звонка только показывает существующее действие. Если сам новый action завершился failed, следующий явный вызов команды разрешает следующий retry; автоматического повтора нет. 409/неизвестный action/конфликт квитанций требуют проверки человеком, не удаления файлов или сброса БД.

Перед повторным inference каждая стадия ищет кеш **известного прежнего failed action**. Для переноса обязательны тот же recording ID, input SHA256 (включая исходный ASR-кеш и его provenance), snapshot, launcher profile, clarification, полный контент upstream outputs и decisions; для feedback также approvedFindings/reviewComplete. Используется старый формат fingerprint, поэтому уже завершённые ASR/emotions/analysis могут восстановиться **до summary**, не вызывая модели заново. Каждый кеш проходит каноническую валидацию завершённой стадии; failed/processing/unknown не принимаются. Partial/пустой B7 handoff сохраняют реальные ограничения, не подменяются ready. При несовпадении fingerprint кеш не используется; повреждённый найденный кеш даёт ошибку, а не фиктивный успех. Артефакты копируются под новым action без изменения содержимого; отдельные private `upload-cache-{actionId}-{stage}.json` фиксируют источник/fingerprint/result SHA. Исторический action и его кеш не меняются. Это описание реализации, не результат живого retry.

### Обычный CLI / Compose (не параллельно локальному supervisor)

Из корня в **отдельном терминале** с PG*/S3/модельными настройками (CLI не читает `.env` сам):

```powershell
& $WorkerPython -B -m pipelines.workspace_worker --poll-seconds 2 --lease-seconds 1800 --attempt-seconds 7200
# Либо обработать не более одного claim и завершиться:
& $WorkerPython -B -m pipelines.workspace_worker --once --lease-seconds 1800 --attempt-seconds 7200
```

Это текущие defaults CLI. Автоматического heartbeat нет: lease обновляется на наблюдаемом прогрессе/границах I/O и по stage-scoped checkpoint(n), а абсолютный attempt deadline ограничивает всю попытку. Стадия без checkpoints должна закончиться в пределах lease. Малый lease для долгого ASR приведёт к потере права публикации, а не к гарантированному успешному восстановлению. Defaults публичной Python-функции `run_once` отличаются: 120 с и пять аренд до абсолютного deadline.

Optional **контейнерный** worker, только когда runtime image/GPU/модели/маршрутизация и PG/S3/provider окружение уже подготовлены:

```powershell
docker compose --profile processing up --build -d
docker compose --profile processing logs worker
```

Профиль запускает отдельный worker вместе с обычными сервисами, но не B4/B5. В поставленном базовом Dockerfile нет GPU-зависимостей, devices или model mounts: без отдельной подготовки реальный ASR недоступен, а профиль не превращает его в CPU fallback. Пустая очередь может при этом успешно опрашиваться. Не запускайте host и Compose workers случайно на одной общей очереди ради smoke-проверки.

Не запускайте обе host-команды ради одной и той же проверки. Worker загружает модельные адаптеры лениво после claim; пустая очередь не проверяет CUDA или provider. Exit 0 у `--once` значит завершение CLI, а не successful action: проверьте status в workspace/SQL, опубликованную версию и её readiness/limitations. При ошибке предыдущий результат остаётся; сырые ошибки не выдаются браузеру. Предложения с `kind:'policy'` worker не выбирает; их текст лежит в `final_ws.policy_proposal`.

## 7. QA: команды, не результаты

Целевая проверка текущих изменений (2026-11-29), без установки пакетов:

```powershell
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = '1'
& $QaPython -B -m pytest tests/test_automatic_report.py -q -p no:cacheprovider
```

Наблюдалось **8 passed**, одно deprecation warning Starlette/TestClient об httpx. Использованы существующие private PG16-фикстуры, MemoryS3 и синтетический stage callback с запретом внешней сети. Проверены четыре смысловые части report, полный порядок/поля сегментов, null/zero эмоций, категории и отдельные советы, текст предварительного draft и accept/edit/reject при чтении; assigned/unassigned upload и SQL-repair ставят один ASR, старые объекты — ни одного. Snapshot переопределён только внутри нового модуля тестов синтетическим SHA. Это не browser-render, не реальные модели/S3, не процессный supervisor и не проверка платного лимита. Остальной набор/сборка/frontend/live ниже **не запускались**.

Не запускайте QA против продуктовых PG/S3. Отдельные окружения/пакеты нужны даже при установленном API. Для ручной подготовки QA, при отдельном разрешении на установку:

```powershell
& $QaPython -m pip install -r requirements.txt -r tests/e2e/requirements-e2e.txt pytest coverage ruff pyright
```

Версии QA tooling не закреплены runtime requirements; `FINAL_SPEC.md` описывает профиль, в том числе Pyright 1.1.414. Установка не выполнялась, соответствие текущего executable этому профилю не подтверждено. При portable Python используйте **отдельно выбранный** executable во всех командах вместо `$QaPython`, в том числе `-m pip`; не смешивайте пакеты окружений. Например:

```powershell
& $PortablePython -B -m pytest tests -q -p no:cacheprovider
```

### Контрактные тесты: заранее запущенный private PG16

`tests/conftest.py`/`pg_safety.py` ожидают отдельный disposable PostgreSQL **16** на `127.0.0.1:55437`, user `finalqa`, trust, право создать/удалить случайную БД `final_tests_<uuid>` и применить миграции. Это **не** Compose PG17:55432. Фикстура сама сервер не поднимает и не читает `.env`. Provisioning команды этого кластера не поставлены в README; не перенаправляйте тесты на общую БД ради зелёного статуса.

```powershell
& $QaPython -B -m pytest tests -q -p no:cacheprovider
& $QaPython -B -m ruff check --isolated --select E4,E7,E9,F,I api/workspace.py core/workspace_store.py core/workspace_chat.py core/workspace_jobs.py core/workspace_artifacts.py core/workspace_stages.py core/workspace_policy.py core/workspace_coaching.py pipelines/workspace_worker.py
& $QaPython -B -m ruff format --check api/workspace.py core/workspace_store.py core/workspace_chat.py core/workspace_jobs.py core/workspace_artifacts.py core/workspace_stages.py core/workspace_policy.py core/workspace_coaching.py pipelines/workspace_worker.py
& $QaPython -B -m pyright api/workspace.py core/workspace_store.py core/workspace_chat.py core/workspace_jobs.py core/workspace_artifacts.py core/workspace_stages.py core/workspace_policy.py core/workspace_coaching.py pipelines/workspace_worker.py
```

Это профиль новых orchestration-модулей, не утверждение о lint/type-чистоте перенесённых team ML-блоков. В тестах реальный SQL, но in-memory S3 и детерминированный stage callback: они проверяют приватность, папки, CAS/retry, clarification/restart, fencing, сохранение feedback, а **не качество реальных моделей/живые B4/B5**. Синтетический header-valid MP3 в этих тестах может не быть декодируемой речью.

Для отдельного branch coverage с файлом вне checkout, заранее убедившись в существовании выбранного родительского temp-каталога:

```powershell
$env:COVERAGE_FILE = Join-Path $env:TEMP 'opencode\final-workspace.coverage'
& $QaPython -B -m coverage run --branch --source=api,core -m pytest tests -q -p no:cacheprovider
& $QaPython -B -m coverage report --include='api/workspace*.py,core/workspace*.py' --fail-under=80
```

Отчёт ограничен новым workspace orchestration, не vendor ML/tests; агрегатный fail-under не доказывает индивидуальный порог каждого файла. Не коммитьте coverage/cache/logs. Во `frontend` отдельно `npm run build` проверяет TypeScript/Vite, не HTTP/browser/ML.

### Отдельный процессный browser gate D13

```powershell
& $QaPython -B -m tests.e2e.full_run --mode offline
# Если нужен установленный Chrome вместо Edge:
& $QaPython -B -m tests.e2e.full_run --mode offline --browser-channel chrome
```

Требует готовый `frontend/dist`, checkout без `.env`, CPython 3.11+, pgserver с бинарниками PG16, moto, Playwright, psutil, установленный системный Edge/Chrome и ffmpeg в PATH. E2E dependencies вынесены в `tests/e2e/requirements-e2e.txt`; runner не устанавливает пакеты/браузер/веса. Создаёт собственные PG16 и S3-compatible HTTP moto на loopback, API и worker в отдельных процессах; disposable родитель `%TEMP%/opencode` должен существовать. Обычный `pytest tests` этот сценарий не запускает.

Offline подменяет **только stage inference**, не маршруты, PG, S3 HTTP, lease, артефакты или UI. Генерируется настоящий проигрываемый тон MP3 без речи: последующая расшифровка — fixture, не распознавание тона. Offline PASS, если получен, не подтверждает runtime B1/B2/B3/B4/B5/B6/B7 или качество моделей. Нормальный строковый output/JSON, mock, in-process test, HTTP 200, exit 0 worker и наличие GPU env vars **не являются live gate**. Возвраты runner: 0 PASS, 1 RED, 2 BLOCKED; следующие после первого отказа checkpoints остаются непроверенными. Подробности и исторический baseline RED в `tests/e2e/README.md` не являются результатом проверки текущего кандидата.

### Live: только с отдельным разрешением и бюджетом

Пример вызова с **реальными именами настроек stage адаптера**, но пути/бюджет/credentials задаёт оператор, не этот документ:

```powershell
& $QaPython -B -m tests.e2e.full_run --mode live `
  --authorize-live --budget-usd <согласованный-положительный-лимит> `
  --spoken-mp3 'C:\private-synthetic\acceptance.mp3' --confirm-synthetic-speech `
  --weights $env:BLOCK1_ASR_DIR --weights $env:BLOCK1_DIAR_DIR `
  --provider-url-env BLOCK3_GPT_URL --provider-key-env BLOCK3_GPT_KEY `
  --provider-model-env BLOCK3_GPT_MODEL `
  --block4-url-env BLOCK3_POLICY_URL --block5-url-env BLOCK3_FACT_URL `
  --live-env BLOCK1_ASR_DIR --live-env BLOCK1_DIAR_DIR --live-env ROUTERAI_API_KEY
```

`<...>` — placeholder, заменяется числом до исполнения. `BLOCK5_SNAPSHOT_ID` runner переносит отдельно; нужен настоящий lowercase SHA. Optional B6 lookup передавайте двумя `--live-env` только при отдельно совместимом catalogue сервисе. QA executable в live должен сам видеть GPU-пакеты: runner запускает production worker через собственный `sys.executable`, а не `$WorkerPython`. Отдельный E2E network allowlist формируется из API/S3 и трёх указанных service/provider URL; фиксированный B6 RouterAI origin и дополнительный catalogue origin должны укладываться в него. При несовпадении B3 provider origin с RouterAI у B6 возможен отказ guard; не обходите ограничение, согласуйте поддержанный live-профиль отдельно.

Live не импортирует offline_worker, требует разрешённую synthetic **речевую** запись и проверяемое замечание; отсутствие findings не превращает сценарий в PASS. `--weights` проверяет лишь наличие файлов известного формата, не совместимость моделей. Положительный budget runner — прежняя декларация разрешения его CLI, не enforcement расходов; локальный release больше не имеет денежного cap (§6). E2E runner этой правкой не изменяется. TCP readiness B4/B5 не доказывает HTTP/pin/качество модели. B4/B5 запускаются отдельно с собственным разрешённым provider окружением; runner не поднимает их автоматически. Недостающие prerequisites → BLOCKED; несовместимая реальная стадия после preflight → RED. Допустимый B7 handoff не ломает публикацию, но не доказывает live-готовность B7. Полный выбранный live-сценарий должен реально пройти на production callback; partial/недоступные блоки сообщаются отдельно.

## 8. Оставшиеся setup/integration gaps

1. Production GPU/image: psycopg уже в base requirements, optional worker уже в Compose; остаются проверенная CUDA-матрица B1, ffmpeg/ffprobe, GPU devices/model mounts, полные локальные модели и корректный lease под длительность стадий. Одних env path vars в базовом образе недостаточно.
2. B4/B5: entrypoint поставлены и команды выше сверены по коду; подготовить writable постоянный single-writer policy store, готовый B5 evidence markdown с действительным SHA, server-only RouterAI key/бюджет и внутреннюю маршрутизацию. Это setup/configuration gaps, а не отсутствие серверной реализации; проверок доступности здесь не было.
3. B6: lookup-клиент поставлен; либо оставить optional enrichment выключенным, либо предоставить совместимый numeric catalogue-query endpoint; B5 FactRequest/content SHA не его протокол/ID. Согласовать E2E network allowlist с фиксированным B6 provider и optional catalogue origin.
4. B2: HTTP runtime подключён, но полные T/A и доступность сервиса требуют live-проверки. B7: генератор подключён после полного ревью, но draft/handoff и human feedback не доказывают его успешный запуск или доставку. Четыре части публичной проекции не равны оформленному B7.
5. Policy: есть локальные предложения и безопасный клиент, **нет** completed trusted approval/outbox dispatch/ack. Общая cookie/имя оператора не авторизация на глобальные изменения.
6. Эксплуатация: отдельные identity provisioning/ACL, GC orphan artifacts, retention/deletion, SMTP/уведомления не реализованы в workspace. S3/PG atomicity ограничена metadata repair по известному ID, не полным reindex.
7. QA: целевой pytest выше выполнен на готовом QA venv/private PG16:55437; полный набор, production frontend build/browser D13, runtime/Compose/quality/live acceptance **в этой задаче не выполнялись**. Для них отдельно подтвердить prerequisites и разрешённый live budget/fixture.
