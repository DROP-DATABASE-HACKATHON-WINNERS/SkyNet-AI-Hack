# D13: отдельный процессный/browser gate

Из корня **проверяемого checkout**, без `.env`:

```powershell
# Установка — отдельная ручная операция, runner ничего не устанавливает.
$python = 'C:\Users\ddstu\AppData\Local\Temp\opencode\final-env\Scripts\python.exe'
& $python -m pip install -r requirements.txt -r tests/e2e/requirements-e2e.txt
# В frontend/ выполните npm ci и npm run build, затем вернитесь в корень.
& $python -B -m tests.e2e.full_run --mode offline
# Альтернатива установленному Edge:
& $python -B -m tests.e2e.full_run --mode offline --browser-channel chrome
```

Требуются CPython 3.11+, установленный системный Chromium (Chrome/Edge), локальный
`ffmpeg` в PATH, Playwright >=1.51 (`filter(visible=True)`) и `pgserver` с бинарниками
**PG16**. На Windows нужен обычный
неповышенный пользователь; PostgreSQL не должен запускаться от root на Unix.
Disposable каталоги создаются только под существующим `%TEMP%/opencode`
(`$TMPDIR/opencode`/`/tmp/opencode` на Unix); заранее создайте и разрешите этот
родительский каталог, если его нет. В рабочем QA окружении он уже существует.
`--headed` показывает браузер. Playwright browser download не нужен и не вызывается.
Сборка — реальный `frontend/dist`, раздаваемый production
`create_app(static_dir=...)` через отдельный uvicorn. Vite/dev server и TestClient
не используются. Это не pytest-модули: обычный `pytest tests` gate не запускает.
Раннер не импортирует `tests/conftest.py` и не подключается к PG контрактных тестов.

## Что исполняется

1. Новый локальный кластер PG16 на случайном loopback-порту, новая случайная БД.
   `initdb`/`postgres` из установленного pgserver; **все фактические**
   `api/db/migrations/V*.sql` в сортированном порядке исполняются без переписывания.
   `call_qa` создаётся перед ними, как default schema Flyway. Перед CREATE DATABASE
   проверяется `data_directory`; чужой кластер недопустим.
2. Отдельный `python -m moto.server` на случайном loopback-порту. Бакет
   `team-datasets` существует **только в этом новом moto**, а не в реальном S3.
   Проверяется принадлежность слушающего сокета дереву дочернего процесса.
3. В offline ffmpeg генерирует 12 секунд синусоидального тона в настоящем MP3.
   Chromium сначала реально декодирует его в отдельной prerequisite-странице.
   Этот probe **не** заменяет последующие проверки actual UI player: воспроизведение
   выполняется кнопкой, pause — кнопкой, seek — slider и кнопками цитат.
   Тон **не содержит речи**: transcript/findings далее являются явной offline
   заменой inference, а не распознаванием тона.
4. Production FastAPI в отдельном процессе и production собранный UI в Chromium.
   Только API-процесс явно получает `APP_ENV=development` и
   `SKYNET_LOCAL_BROWSER_SESSION=1`; launcher подключает существующий
   `api.local_session.create_router` с фактическим портом, слушает `127.0.0.1`
   и запускает uvicorn с `proxy_headers=False`. До открытия UI новый browser
   context не имеет private cookie, а `/api/calls/access` возвращает
   `unlocked:false`. Открытие `/calls` само вызывает `POST /api/calls/workspace`;
   runner наблюдает ответ 200 с `unlocked:true` и проверяет доступ через HTTP.
   Ручного ввода кода, прямого bootstrap POST от runner и подстановки cookie нет:
   подписанную HttpOnly cookie выдаёт существующий серверный router.
5. UI загружает MP3 с ID/именем оператора; проверяются реальный POST/raw bytes,
   S3 bytes, очередь initial ASR, folder/owner, открытие звонка через папку.
6. UI отправляет неоднозначный rerun: содержательный вопрос об этапе, без новой
   задачи. Перезапуск сервера + reload должны сохранить вопрос. Через UI создаётся
   запрос деталей policy и конкретное **pending** предложение, без публикации.
7. Отдельный worker вызывает production `core.workspace_jobs.run_once(execute)`.
   **Только offline `execute(stage, context)` заменяет вычисления моделей**.
   Не заменяются маршруты, PG, S3 HTTP, claims, artifact IO, версии и публикация.
   Проверяются pending → running → succeeded, ровно пять стадий и их upstream
   context, версия результата, реальные JSON-артефакты в S3 и цитируемые сегменты UI.
   Число S3-объектов и упаковка стадий не задаются: допускается один bundle или
   несколько объектов. Проверяется наличие опубликованных сегментов/findings в
   прочитанных JSON, неизменность прежних байтов после rerun и сохранность S3 после
   рестарта. Пустые JSON вместо evidence не проходят.
8. UI принимает, редактирует и отклоняет findings. Адрес, подтверждённый в вопросе,
   отклоняется; рекомендация по нему не должна входить в feedback. Сохранённые
   decisions и точный feedback проверяются после ещё одного рестарта/reload.
9. UI запрашивает named summary rerun; production worker выполняет только summary
   и feedback. Старый результат остаётся до публикации, upstream не изменяется,
   прежние artifacts/decisions сохраняются. Offline дополнительно проверяет
   реальный failed action при исключении inference и сохранение последнего успеха.
10. Финальный restart/reload, повторный вход в звонок через папку, точные prefix/
    suffix Range=206 и невозможный Range=416, реальное воспроизведение и seek
    через slider в середину **фактической** конечной длительности, а не фиксированные
    5 секунд. `currentTime` только читается: тест не устанавливает его и не вызывает
    `audio.play()`/`pause()` через JavaScript. `Показать основания` раскрывает evidence
    конкретного finding; переход по timed citation должен реально изменить позицию
    на её startMs. У citation с неизвестным временем не должно быть seek button.
    Отдельный анонимный browser context не получает private audio/chat/folders/
    decisions, даже для публично проигрываемой synthetic записи из allowlist.
    В нём выполняются только HTTP-запросы, без открытия SPA, которое намеренно
    выдаёт сессию на доверенном loopback. До/после проверяется `unlocked:false`;
    ответы отказа не должны раскрывать приватные тексты. Это проверка анонимного
    HTTP-доступа, не утверждение о locked UI после его открытия.

Все критические изменения состояния инициирует UI. Read-only HTTP/S3 проверки
не подменяют пользовательские действия. Прямые POST без cookie используются
исключительно для отрицательной проверки авторизации. Публичная synthetic запись
seed-ится лишь в private moto, используя документированную PUBLIC_RECORDING_IDS.
Не вызываются отправка писем, уведомления или trusted policy publication.

### Уточнённый публичный accessibility-контракт

- Upload: точная кнопка `Добавить запись`, видимый dialog, поля `ID оператора ·
  необязательно` / `Имя оператора`. Native file selection не отправляет POST.
  После выбора файла тест ждёт enabled `Сохранить и открыть запись` **внутри modal**
  и всегда нажимает её внутри response wait; проверяет единственный настоящий raw POST.
- Папка: видимый `summary` нужного оператора раскрывает свой `details`; ссылка на
  звонок ищется с ожиданием асинхронной загрузки только внутри этой папки.
- Chat: `Чат по звонку` открывается явно после каждого reload; история проверяется
  внутри drawer. Перед review drawer явно закрывается, а не обходится force click.
- Finding: кнопки и обновлённая label рекомендации ищутся только в конкретном
  видимом `listitem`. Reject — `Снять`; edit/save не могут попасть в соседний
  редактор или глобальный status. Для citations сначала нажимается `Показать
  основания`, затем проверяются visible evidence и реальный seek.
- Visible filtering и role/exact-name scoping исключают скрытые responsive clones
  и совпадающий status text. Несколько видимых подходящих элементов — ошибка,
  а не произвольный `.first` или выбор скрытого дубля.

## Изоляция и результат

Исходное окружение не наследуется целиком: используется allowlist системных OS
переменных. PG routing/passfile, AWS config, S3 endpoint и случайный access code
задаются заново. HOME/APPDATA/cache/TEMP направлены в disposable каталог.
Windows Chromium требует настоящий OS USERPROFILE для PathService; только browser
получает этот указатель, но Playwright создаёт отдельный temporary user-data-dir,
без существующего browser profile. В browser env нет PG/S3/provider ключей.
Сервисы и worker получают только private PG и moto плюс явно разрешённые live
настройки; Python network guard запрещает прочие endpoints. Он не является
системным firewall: native libpq отдельно закреплён private PG* настройками,
а поведение native библиотек реальных моделей этим guard не сертифицируется.
Browser HTTP/WS перехват разрешает только origin тестового приложения.

Запущенные через `Child` процессы изолируются при создании. На Windows создаётся
собственный безымянный Job Object с KILL_ON_JOB_CLOSE и без breakaway. Процесс
создаётся suspended, включается в job **до** ResumeThread; невозможность containment
даёт ошибку, а не fallback. Cleanup завершает весь job и проверяет active=0,
даже если исходный процесс уже завершился. Передаётся только NUL stdio handle.
На Unix процесс запускается в новой session/process group; cleanup сигналит
только этой группе и проверяет отсутствие живых членов. Намеренный Unix setsid/
выход из группы не является проверенным сценарием; обычные осиротевшие потомки
остаются в группе. Поиск потомков текущего PID не является основой очистки.
Отдельные соседние jobs/groups не затрагиваются.

Finally/ExitStack выполняются при assertion, timeout и Ctrl-C. PG останавливается
по своему disposable data directory; temp audio/PG/browser/audit удаляются.
Kill-on-close помогает при смерти Windows-родителя, но удаление файлов и Unix
cleanup при force-kill/отключении питания Python finally гарантировать не может.
Внешний CI timeout должен оставлять время на graceful shutdown.

HTTP readiness: 30 с; отдельный HTTP вызов: 1–10 с; UI: 15–30 с;
worker: 180 с offline / 900 с live (`--worker-timeout 1..1800`). Нет бесконечного
polling. Сырые exception/SDK/child/browser logs, response bodies, cookies и ключи
не печатаются, **включая тексты AssertionError**. Вывод — JSON с уже пройденными
checkpoints, максимум 256 progress STEP и отдельным итогом. Диагностика содержит
только bounded статические коды `phase`, `step`, `action`, `expectedRole` и одну
фиксированную категорию `failure`; не содержит URL, recording/finding ID, имён
операторов, locator names, model/response text или repr исключений. Сбой сохраняет
контекст первой упавшей операции до finally/cleanup, например:

```json
{"status":"RED","phase":"upload","step":"assign-and-upload","action":"wait-response","expectedRole":"none","failure":"timeout"}
```

`click`/`fill`/`locate`/`wait-response` различаются. Долгие HTTP/worker/navigation/
media операции также имеют phase/step. Это диагностика того, **где** произошёл
сбой, не догадка о причинах ошибки приложения.

- exit **0 / PASS** — весь выбранный сценарий выполнен;
- exit **1 / RED** — assertion/implementation failure, либо нераскрытая SDK ошибка;
- exit **2 / BLOCKED** — нет dependency/build/browser/live prerequisites.

Последующие checkpoints после первой ошибки **не проверены**, а не skipped/pass.
Runner не меняет исходники, Git, `.env` и production конфигурацию.

## Live: отдельный разрешённый запуск, не автоматический fallback

`--mode live` **не импортирует offline_worker**: запускается production модуль
`pipelines.workspace_worker` с `--once` (через runpy после safety network guard).
Stage callback и model doubles отсутствуют. Та же UI/HTTP/S3/PG трасса проверяет
непустой результат и цитаты без ожидания точной формулировки/ID/числа findings.
В live принимается реальная рекомендация первого finding; offline-specific
искусственные findings и намеренный сбой inference не используются.

До каких-либо обращений к моделям нужны **все** prerequisites:

- `--authorize-live --budget-usd <положительный лимит>`: явное разрешение;
  это декларация бюджета, **не механизм ограничения расходов**. Hard cap должен
  быть выставлен на стороне provider отдельно;
- `--spoken-mp3 <путь>` и `--confirm-synthetic-speech`: только разрешённая
  синтетическая речевая запись, не tone, не клиентские/командные данные. Подберите
  сценарий с reviewable нарушением действующей pinned policy; пустой findings
  не превращается в PASS, но это не универсальный тест качества модели;
- `--weights <путь>` для каждого необходимого локального набора весов;
  проверяется наличие непустого известного формата, не совместимость модели;
- имена настоящих production env vars для provider URL/key/model и внутренних
  B4/B5 URL: пять `--*-env` аргументов ниже. Значения берутся только из явно
  выбранных переменных текущего процесса, `.env` не читается;
- `BLOCK5_SNAPSHOT_ID` с pinned **content SHA256**, а не numeric catalogue ID;
- прочие production model path/config vars через повторяемый `--live-env NAME`.
  Все нужные production настройки должны быть переданы явно. Isolation/routing,
  Python, notifications/mail env через этот механизм переопределять нельзя.

Имена ниже — **пример placeholders**, а не новый контракт stage адаптеров:

```powershell
& $python -B -m tests.e2e.full_run --mode live `
  --authorize-live --budget-usd 0.10 `
  --spoken-mp3 'C:\private-synthetic\acceptance.mp3' --confirm-synthetic-speech `
  --weights 'C:\local-models\asr' --weights 'C:\local-models\emotions' `
  --provider-url-env ACTUAL_PROVIDER_BASE_URL `
  --provider-key-env ACTUAL_PROVIDER_API_KEY --provider-model-env ACTUAL_PROVIDER_MODEL `
  --block4-url-env ACTUAL_BLOCK4_URL --block5-url-env ACTUAL_BLOCK5_URL `
  --live-env ACTUAL_ASR_MODEL_PATH --live-env ACTUAL_EMOTION_MODEL_PATH
```

Без prerequisites live возвращает nonzero **BLOCKED**, никогда green/skipped.
Если конфигурация/веса формально есть, но реальная стадия недоступна/несовместима,
worker failure делает gate RED. Никаких установок, model downloads, production
executable overrides или provider retries в harness нет. Доступ к явно указанным
provider и внутренним B4/B5 разрешается только после opt-in. Веса и реальные
service/model contracts подтверждаются реальным исполнением, не наличием файла.
До worker проверяются также private DNS-адреса и TCP-доступность B4/B5;
недоступный endpoint даёт BLOCKED. Это не проверка HTTP-контракта или качества ML.

## Исторически проверено на baseline ba8d415 (до автоматического входа)

Повторён после уточнения accessibility-контракта, на том же ba8d415 / выделенном
QA Python: 7 SQL миграций в новом PG16, private moto HTTP, production FastAPI,
декодирование synthetic MP3 в Edge, actual built UI и вход через форму прошли.
Первый feature assertion по workspace folders остаётся **RED / exit 1**:

```json
{"status":"RED","phase":"workspace","step":"read-private-folders","action":"http-get","expectedRole":"none","failure":"assertion"}
```

Disposable runtime удалён после очистки принадлежащих запуску процессов. Исторически
эта отсутствующая baseline route давала 404 вместо 200; текущие diagnostics намеренно
не выводят response/exception text.
Это не missing dependency. Остальные feature checkpoints до интеграции **не
подтверждены**; в частности, селекторы будущих folder/upload/review controls
требуют запуска на candidate. Они используют accessible имена/видимый текст,
а не скрытую реализацию. `--mode live` без opt-in → BLOCKED/exit 2;
оплачиваемые запросы и настоящие модели при написании runner не запускались.
Эта историческая трасса с формой входа не подтверждает новый автоматический
bootstrap. После изменения входа интеграционный/browser gate нужно повторить
отдельно, когда перезапуск приложения завершён. Upload-селекторы и подписи
изолированной fixture согласованы с текущим `RecordingUpload.tsx`:
`ID оператора · необязательно` и `Сохранить и открыть запись`. Остальные
UI-селекторы намеренно не меняются; эти правки сами по себе не делают полный
gate зелёным.

## Прямые регрессии harness, без доступа к приложению

```powershell
& $python -B -m tests.e2e.runner_regression
& $python -B -m tests.e2e.regression
# Ожидаемый отдельный RED/exit 1: настоящий TimeoutError на disabled UI button.
& $python -B -m tests.e2e.regression --diagnostics-red
```

`runner_regression` отдельно проверяет guards автоматического входа, порядок
response wait → открытие UI, loopback/router/proxy параметры launcher и opt-in
только API-процесса, анонимные HTTP-проверки без навигации. Это unit doubles
браузера и launcher, не подтверждение реальной выдачи cookie или integrated gate.

`regression` проверяет отложенного потомка после раннего завершения родителя и
после реального bounded subprocess timeout. Потомок должен исчезнуть и не создать
отложенный файл; одновременно отдельный контрольный процесс обязан остаться жив
и создать собственный файл. Cleanup повторно вызывается для проверки идемпотентности.
Контрольный процесс затем отдельно закрывается своим владельцем.

Дополнительно проверяются допустимость одного bundle / нескольких JSON-объектов,
отклонение отсутствующих/пустых/изменённых/удалённых artifacts; настоящий браузерный
TimeoutError без утечки чувствительно выглядящего locator text; MP3 на 0.4 секунды
с настоящими browser button/slider действиями и seek внутри измеренной длительности.
`ui_fixture.py` отдельно проверяет modal upload с отложенным enabled submit,
summary/async link, повторное открытие drawer после reload, закрытие перед review,
обновлённую label редактора и `Снять`. Есть скрытые responsive дубли и совпадающий
status text. Проверяются раскрытие evidence, timed seek и отсутствие unknown-time
seek; намеренно сломанный no-op seek и лишняя unknown-time кнопка обязаны провалиться.
Route fulfill и media property setters существуют **только в этой самостоятельной
fixture** (в обработчиках её кнопок/slider), никогда не в full-program runner.
Это не приложение и не доказательство интеграции с production S3/PG/worker.

Проверено выделенным QA Python на **Windows / системном Edge**: regressions exit 0;
отдельный diagnostic RED exit 1 с точными безопасными кодами. Windows Job Object
ветка исполнена реально. Unix session/group ветка здесь **не исполнялась** и требует
того же запуска на Unix. Новый интегрированный продукт не открывался и не запускался;
источник прежнего integrated timeout без такого доступа не установлен. Проверка
нового UI против product candidate остаётся необходимой; baseline её не достигает.
