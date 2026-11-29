# SkyNet QA

Веб-интерфейс показывает общий журнал и папки операторов. Папки ранжируются по самому критичному звонку. Рабочее пространство открывается автоматически. В нём можно загрузить CSV с колонками «Имя» и «Email», назначить операторов, запустить разбор и отредактировать обратную связь. Три обезличенные локальные расшифровки отображаются в публичных карточках.

В Dokploy оставьте `SKYNET_WORKSPACE_ENABLED=0`, пока PostgreSQL, Redis и воркер ASR не подключены. Справочник операторов и черновики используют имеющийся RustFS и не требуют этой настройки.

Для автоматического открытия пространства веб-приложению нужны настройки S3 и `RECORDINGS_ACCESS_TOKEN` длиной от 24 символов. Этот токен подписывает cookie браузера.

Для работы AI-помощника в персональном пространстве укажите ключ и модель RouterAI в технических настройках. Для общего пространства можно задать `REVIEW_LLM_MODEL` и `REVIEW_LLM_API_KEY` на сервере. `REVIEW_LLM_BASE_URL` по умолчанию указывает на RouterAI.

В разделе «Настройки → Технические → Электронная почта» можно подключить ящик Яндекс Почты или Почты Mail, указать имя отправителя, адрес для ответов и подпись. Письмо отправляется назначенному оператору из карточки звонка. Веб-приложению нужен исходящий доступ к портам SMTP. При отдельном развёртывании `pipelines.feedback_service:app` или использовании профиля `feedback` в Compose задайте `FEEDBACK_SERVICE_URL` и одинаковый `FEEDBACK_SERVICE_TOKEN` у веб-приложения и сервиса. Параметры `SMTP_*` задают общий ящик команды.

Из корня проекта запустите:

```sh
docker compose up --build -d
```

Откройте [рабочее место руководителя](http://127.0.0.1:8000). Загрузите запись или вставьте расшифровку с ролями. Для первого распознавания worker скачивает веса faster-whisper; для первого наполнения каталога нужен доступ к skynet.ru. Результаты и модели сохраняются в томах Docker.

## Маршрут звонка

1. FastAPI сохраняет запись в общем томе или настроенном RustFS и ставит её ID в Redis. Готовая расшифровка сразу поступает на анализ.
2. Worker распознаёт речь, сохраняет сегменты и таймкоды слов. Для раздельного стерео задайте ASR_STEREO_ROLES=operator,client только при подтверждённом порядке каналов. Для моно роль определяется по характерным фразам текста. Без явного признака сохраняется unknown.
3. Без ключей работают локальные правила. С параметрами провайдера внутренний сервис analysis запускает модели эмоций и блок 3. Анализ закрепляет снимок тарифов, передаёт реплики аналитикам, возвращает замечания с привязкой к тексту. Полный отчёт доступен в карточке звонка через API.
4. Руководитель сверяет замечания с аудио, принимает, исправляет или снимает их и сохраняет обратную связь. Сводка, помощник и итоговое сообщение используют существующую локальную логику.

## Настройка моделей

Скопируйте .env.example в .env для настройки интеграций. Для блока 3 задайте BLOCK3_GPT_URL, BLOCK3_GPT_MODEL и BLOCK3_GPT_KEY. Адрес должен вести на совместимый chat/completions endpoint. Версию и текст политики задают BLOCK3_POLICY_VERSION и BLOCK3_POLICY_PROMPT. Внешний справочник правил подключается через BLOCK3_POLICY_URL. Для существующей базы укажите действующий пароль роли в TARIFF_READER_PASSWORD. При первом запуске на новой базе приложение задаёт пароль этой роли. Тарифный инструмент читает опубликованный снимок под ролью skynet_tariff_reader и может проверить явно сформулированную базовую месячную цену при известных тарифе, регионе и дате. Недостаток данных даёт unknown.

Для текстовых эмоций задайте EMOTION_TEXT_URL, EMOTION_TEXT_MODEL и EMOTION_TEXT_KEY. Для акустической модели включите INSTALL_HUBERT=1 при сборке и укажите EMOTION_AUDIO_MODEL (модель DUSHA из BLOCK2_RUN). Передача звонков внешнему провайдеру включается настройкой соответствующей модели.

## Сервисы и диагностика

```sh
docker compose ps -a
docker compose logs --tail=50 app audio_worker analysis side_processes
docker compose exec side_processes python -m core.processes.skynet_data_update --once
```

db хранит данные, migrate однократно применяет SQL Flyway. side_processes обновляет публичный каталог SkyNet. app обслуживает UI и API, redis хранит очередь, audio_worker занимается распознаванием, analysis обслуживает запросы моделей. Адреса без подтверждённого покрытия отображаются как неизвестные.

[Контракт API](docs/API_CONTRACT.md) · [Архитектура](docs/ARCHITECTURE.md) · [Модель PostgreSQL](api/db/README.md) · [Контракт агентов](BLOCK3_RUN.md)

Модели-фактчекеру доступна функция read_skynet_catalogue. Она читает восемь представлений tariff_tool из снимка звонка: тарифные факты, предложения по регионам, доступность домов, модели и условия получения оборудования, ТВ-пакеты, их привязку к тарифам и состав каналов. Требуется поддержка function calling у провайдера. Пустая выдача означает отсутствие подтверждения.

Общие цвета, шрифты и тени заданы в `frontend/src/styles.css`; рабочий экран использует палитру исходного шаблона.

## Деплой в Dokploy на Ubuntu 24.04

1. В проекте **Hackathons** создайте **Application**, подключите Git-репозиторий и выберите ветку хакатона.
2. Выберите **Build Type → Dockerfile**, укажите `Dockerfile` в корне репозитория и корневой build context `.`. Оставьте стандартную команду запуска образа.
3. В **Environment** задайте `APP_ENV=production`. Для Web/API оставьте `TELEGRAM_BOT_TOKEN` пустым. При использовании RustFS и уведомлений перенесите нужные значения из таблицы ниже. Ключи храните в Dokploy.
4. Если нужен Telegram-бот, задайте токен и в **Advanced → Cluster Settings** установите **Replicas** в `1`. Добавьте сеть `bridge` в настройках сети приложения в Cluster Settings на командном VPS и сохраните `dokploy-network` для Traefik. Убедитесь, что для `bridge` включён IPv6 и у VPS есть IPv6-маршрут наружу. Название или доступность сетевого раздела зависят от версии Dokploy. Сверьте текущую конфигурацию VPS, если интерфейс не позволяет выбрать `bridge` для Swarm-сервиса. [Сети Dokploy](https://docs.dokploy.com/docs/core/networks) · [IPv6 в Docker](https://docs.docker.com/engine/daemon/ipv6)
5. Направьте DNS-запись `<slug>.ddbaseai.ru` на VPS. В **Domains** добавьте хост `<slug>.ddbaseai.ru`, задайте **Container Port** `8000` и включите HTTPS с Let's Encrypt. [Настройки доменов Dokploy](https://docs.dokploy.com/docs/core/domains)
6. Нажмите **Deploy**. Проверьте логи и откройте `https://<slug>.ddbaseai.ru/health`. Затем откройте главную страницу и отправьте тестовый запрос. При включённом боте дополнительно проверьте `/start` в Telegram.

Эти шаги относятся к Web/API: корневой Dockerfile не устанавливает GPU-стек, FFmpeg или модели Блока 1. GPU worker разворачивается отдельно с общей БД и хранилищем аудио; для данных нужны постоянные тома с правом записи UID `10001`. До внешнего доступа необходимы аутентификация, ограничения доступа и проверка развёртывания: `APP_ENV=production` сам по себе их не включает.

## Переменные окружения

| Переменная | Назначение |
| --- | --- |
| `APP_ENV` | Метка среды. В примере `development`, в Dokploy задайте `production`. |
| `SKYNET_WORKSPACE_ENABLED` | Подключает DB/ASR API (`/api/workspace`); по умолчанию выключен. |
| `SKYNET_ALLOW_LOCAL_WORKSPACE` | Для локальной разработки разрешает DB/ASR API без S3-токена только loopback-клиентам и только когда `APP_ENV` не `production`. По умолчанию выключен. |
| `DATABASE_URL` | SQLAlchemy URL. По умолчанию SQLite `sqlite:///./data/skynet.db`; для команды используйте PostgreSQL URL. |
| `SEED_DEMO_DATA` | Добавлять ли учебные диалоги при первом запуске (по умолчанию `true`). Шесть тарифов добавляются при пустой таблице независимо от флага. |
| `REDIS_URL` | Redis для очереди `audio`. Если пусто, загрузки сохраняются без фоновой транскрибации. |
| `BLOCK1_ASR_DIR`, `BLOCK1_DIAR_DIR` | Полные локальные каталоги CTranslate2 large-v3-turbo и pyannote Community-1; диаризация нужна для `mixed`. |
| `ASR_MODEL` | Только legacy ASR для `mixed`, например `small`; может скачивать веса. Для Блока 1 оставьте пустым. `ASR_DEVICE`, `ASR_COMPUTE_TYPE`, `ASR_LANGUAGE` относятся только к legacy. |
| `ROUTERAI_API_KEY`, `ROUTERAI_BASE_URL`, `ROUTERAI_ASR_MODEL` | Необязательный внешний ASR для `mixed`, если не настроены Block 1 и `ASR_MODEL`. Аудио отправляется провайдеру; роли и таймкоды приблизительные, эмоции не распознаются. |
| `LOCAL_AUDIO_DIR` | Локальная папка для записей, по умолчанию `data/audio`. |
| `BLOCK1_JOB_TIMEOUT_SECONDS` | Таймаут RQ: по умолчанию и минимум 3300 с, максимум 7200 с. |
| `BLOCK1_PROCESSING_LEASE_SECONDS` | Срок владения задачей: по умолчанию и минимум таймаут RQ + 300 с, максимум 8000 с. |
| `TELEGRAM_BOT_TOKEN` | Токен для polling. Пустое значение отключает бота. |
| `S3_ENDPOINT` | URL S3 API RustFS со схемой. |
| `S3_ACCESS_KEY`, `S3_SECRET_KEY` | Ключи доступа к RustFS. |
| `S3_BUCKET` | Имя бакета, например `team-datasets`. |
| `S3_ARTIFACT_KEY` | Ключ объекта внутри бакета, например `my-slug/models/model.onnx`. Пустое значение отключает загрузку при старте. |
| `S3_ARTIFACT_PATH` | Локальный путь, по умолчанию `artifacts/model`. Для повторного использования файла после пересоздания контейнера подключите том с правом записи для UID `10001`. |
| `NOTIFY_URL` | В командной среде используйте `https://notify.ddbaseai.ru/api/event`, как в `.env.example`. Без настройки клиент использует базовый URL `https://ddbaseai.ru` и добавляет `/api/event`. |
| `NOTIFY_API_KEY` | Bearer-ключ для отправки событий. |

## Автоматический разбор журнала на Windows-ноутбуке

Веб-приложение сохраняет загрузку в RustFS и показывает ход обработки в карточке звонка. `pipelines.web_worker` проверяет задания раз в 12 секунд, распознаёт речь на локальной NVIDIA GPU и сохраняет расшифровку, замечания, резюме и оценку обратно в RustFS. Ноутбук должен быть включён и иметь доступ к RustFS и RouterAI. Входящий порт для агента не нужен.

В корневом `.env` задайте `ROUTERAI_API_KEY` своим ключом. В `SKYNET_GPU_WORKSPACES` перечислите через пробел идентификаторы браузеров из «Настройки → Технические → Локальный GPU-агент». Без идентификаторов агент обрабатывает общий набор. Служебные настройки RustFS агент дочитывает из `~/.codex/.env.s3`. Локальные веса Whisper берутся из `data/local-asr/model` или `BLOCK1_ASR_DIR`. Снимок для проверки фактов должен находиться в `data/block5` под именем `<snapshot_id>.md`.

```powershell
# В текущей рабочей копии, если зависимости установлены в data/.
$env:PYTHONPATH='data/diarization-extras;data/diarization-deps;data/web-emotion-deps;data/local-asr/deps;data/integration-deps'
python -m pipelines.web_worker
```

Для однократной обработки существующих записей используйте `--once`. `--retry` повторяет обработку записей со сбоем или неподтверждёнными ролями после изменения настроек. Ключ RouterAI перечитывается во время работы. После изменения списка пространств или путей к моделям перезапустите агент.

Для общего канала или моно настройте `BLOCK1_DIAR_DIR` на локальный Community-1 по инструкции ниже. При проверенном постоянном порядке стереоканалов можно задать `BLOCK1_LEFT_ROLE=operator` или `customer`. При неоднозначных ролях агент проверяет цитаты с помощью GPT и оставляет статус ожидания, если роли по-прежнему нельзя установить. Для оценки эмоций по раздельным дорожкам укажите `EMOTION_AUDIO_MODEL=data/block2/hubert` после скачивания [модели HuBERT DUSHA](https://huggingface.co/xbgoose/hubert-large-speech-emotion-recognition-russian-dusha-finetuned/tree/2eaa20433d7e6d5be7587b5f9f0057527ed274ba) и установки Transformers.

Автоматический разбор использует через RouterAI `openai/gpt-4o-mini`, `z-ai/glm-5.3-flash` и `deepseek/deepseek-v4.1-flash-1017`. В RouterAI передаётся текст разговора с маскировкой распознанных телефонов и email. Для чата и ручной генерации задайте `ROUTERAI_API_KEY` также в **Dokploy → SkyNet → Environment**. Модель по умолчанию `z-ai/glm-5.3-flash`. В `REVIEW_LLM_WORKSPACES` перечислите через пробел ID разрешённых браузерных пространств из окна настроек. Если переменная отсутствует, используется `SKYNET_GPU_WORKSPACES` из окружения веб-сервера. В разрешённых пространствах чат подключается без ввода ключа. При необходимости пользователь может указать отдельный ключ для текущей вкладки.

## Блок 1: фоновая транскрибация командного API

### Зависимости и GPU

Для Windows x64 используйте стабильный Python 3.11 и отдельные зависимости [`requirements-block1.txt`](requirements-block1.txt), включающие базовые web-зависимости. Зафиксированы torch/torchaudio `2.8.0+cu128`, faster-whisper `1.2.1`, CTranslate2 `4.9.1`, pyannote.audio `4.0.3`, torchcodec `0.7.0`, PyAV `18.1.1`, RQ `2.12.0` и dotenv CLI `1.2.4`; это не полный транзитивный lock. `requirements-audio.txt` — старый непинованный legacy-набор.

В активированном окружении, не пересоздавая существующую `.venv`:

```powershell
python -m pip install torch==2.8.0 torchaudio==2.8.0 --index-url https://download.pytorch.org/whl/cu128
python -m pip install -r requirements-block1.txt
python -m pip check
$torchLib = (Resolve-Path '.\.venv\Lib\site-packages\torch\lib').Path
$env:PATH = "$torchLib;C:\ffmpeg\bin;$env:PATH"  # Укажите свой каталог FFmpeg.
ffmpeg -version
ffprobe -version
python -c "import torch, ctranslate2; print(torch.__version__, torch.cuda.is_available(), ctranslate2.get_cuda_device_count())"
```

Нужны NVIDIA GPU с совместимым драйвером, CUDA 12/cuBLAS и cuDNN 9; в Windows их DLL должны быть доступны через `PATH` **до запуска Python в каждом терминале worker**. Каталог `torch/lib` подходит только при наличии нужных DLL. PyAV не заменяет исполняемые `ffmpeg` и `ffprobe`. CPU fallback нет; последовательные фазы не гарантируют достаточную VRAM на любой записи. См. [требования faster-whisper к GPU](https://github.com/SYSTRAN/faster-whisper/tree/v1.2.1#gpu) и [стабильные сборки PyTorch](https://pytorch.org/get-started/previous-versions/).

### Подготовка моделей и запуск

До запуска inference подготовьте полные локальные снимки: ASR в формате **CTranslate2**, Community-1 вместе с подмоделями и исходным `config.yaml`. Для разрешённой загрузки примите [условия Community-1](https://huggingface.co/pyannote/speaker-diarization-community-1), войдите через `hf auth login` и выполните в отдельном online-терминале:

```powershell
hf download mobiuslabsgmbh/faster-whisper-large-v3-turbo --revision main --local-dir .\data\models\faster-whisper-large-v3-turbo
hf download pyannote/speaker-diarization-community-1 --revision main --local-dir .\data\models\speaker-diarization-community-1
```

`main` здесь пример; для воспроизводимого развёртывания используйте согласованные commit SHA и сохраняйте контрольные суммы/лицензии. Токены, записи и веса не помещайте в Git. Whisper — OpenAI, конверсия — Mobius Labs ([MIT и карточка модели](https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo)); Community-1 — команда pyannote, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), с атрибуцией и ссылками на работы из карточки модели.

В `.env` задайте конфигурацию (существующие значения сохраняйте):

```dotenv
DATABASE_URL=sqlite:///./data/skynet.db
LOCAL_AUDIO_DIR=data/audio
REDIS_URL=redis://127.0.0.1:6379/0
BLOCK1_ASR_DIR=data/models/faster-whisper-large-v3-turbo
BLOCK1_DIAR_DIR=data/models/speaker-diarization-community-1
ASR_MODEL=
HF_HUB_OFFLINE=1
TRANSFORMERS_OFFLINE=1
```

Из корня запустите `docker compose up -d redis`, затем API командой из раздела локального запуска (порт **8000**, `/docs`, `/health`). В другом активированном терминале того же корня подготовьте GPU/FFmpeg `PATH` и запустите:

```powershell
python -m dotenv -f .env run --override -- python -m pipelines.worker
```

Worker **сам не читает `.env`**; обёртка загружает его до импорта БД. Он слушает RQ **`audio`**. На Windows используется `SimpleWorker`: одна задача за раз, без периодического heartbeat во время исполнения; процессы распознавания и диаризации изолированы самим Блоком 1. На POSIX используется `Worker`. API и worker должны видеть одинаковые `DATABASE_URL`, `REDIS_URL` (включая номер БД) и сохранённые пути аудио: один корень для относительных путей либо общие тома/хранилище. Для нескольких хостов нужны PostgreSQL (Compose: порт **5432**) и общее аудиохранилище; Redis Compose доступен локально на **6379**. S3 требует одинаковых четырёх настроек доступа из таблицы. `S3_ARTIFACT_*` не подготавливают каталоги моделей Блока 1.

### Режимы, результат и пределы

- По умолчанию **`mixed`**: mono или усреднённое stereo → ASR → диаризация двух голосов. Stereo само по себе не включает `separate`.
- Явный **`separate`**: один настоящий двухканальный файл с независимо записанными участниками; каждый канал распознаётся отдельно. `left_role=operator|customer` задавайте только по проверенным метаданным; иначе оставьте `unknown`. Batch — независимые звонки, не две стороны одного разговора.
- HTTP принимает MP3/WAV/M4A/Ogg/WebM до **100 MiB**, не более 30 файлов в batch. Сервис декодирования ограничен **30 минутами**, 1–2 каналами и 256 MiB на вход; HTTP-лимит строже. ASR/диаризация выполняются последовательно в отдельных процессах с пределом **900 с на фазу**, без сетевой загрузки моделей и CPU fallback; отсутствие моделей приводит к ошибке.
- `GET /api/calls/{id}/block1` выдаёт сохранённый `block1-v1` с репликами и словами только при `ready`. `unknown` означает неизвестную роль/голос/эмоцию, `null` — отсутствие времени или confidence, а не нулевую отметку. Частичные таймкоды не означают полного покрытия текста; подробности в [контракте](docs/API_CONTRACT.md#блок-1).
- Ручной транскрипт имеет приоритет и отменяет актуальность фонового результата. Если очередь недоступна, файл сохраняется для ручного ввода; ошибки модели отражаются в статусе. Публичного ASR retry нет: исправьте окружение и добавьте текст или загрузите новый звонок. `reanalyze` анализирует сохранённые сегменты, а не запускает ASR; успешный ASR сам не пересоздаёт замечания.

Результаты и границы измерений — [BLOCK1_EVALUATION.md](docs/ML/BLOCK1_EVALUATION.md). Калибровочный **probe v1.1** (`experiments/block1_probe.py`, [спецификация](docs/ML/BLOCK1_PROTOTYPE_SPEC.md)) — отдельный A/B-эксперимент над парой выровненных mono WAV, не API/RQ worker. Его времена относятся к отрывку; экспериментальный MMS_FA не входит в рабочие зависимости. WER, точность ролей и таймкодов InfoBayAI без ручного эталона не установлены. `/health` проверяет SQL, не GPU/Redis/модели; команды выше — инструкция, не свидетельство выполненного end-to-end запуска.

См. [контракт API](docs/API_CONTRACT.md) и [архитектуру](docs/ARCHITECTURE.md).

**Блок 4:** [политика оценки и интеграция с блоком 3](docs/BLOCK4_INTEGRATION.md).

**Блок 5:** [проверка фактов и снимки источников](docs/BLOCK5.md).
