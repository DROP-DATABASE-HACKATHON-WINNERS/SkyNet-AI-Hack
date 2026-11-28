# SkyNet QA

Прототип рабочего места руководителя поддержки SkyNet. В очереди видны завершённые разговоры и приоритетные эпизоды; руководитель проверяет транскрипт с таймкодами, принимает, уточняет или снимает замечания и сохраняет итоговую обратную связь оператору. В интерфейсе также есть тарифы из задания, проверка покрытия (если внесены адресные данные) и помощник для пересборки выжимки.

Первый запуск создаёт локальную SQLite-базу `data/skynet.db` и добавляет два учебных диалога и шесть тарифов. Базовый анализ и чат работают локально как демонстрационная логика, без внешней LLM. В ветке `dima_a1_blok1` реализована опциональная интеграция Блока 1: локальные ASR и диаризация через Redis/RQ; роли назначаются консервативно, эмоции остаются `unknown`. Это описание кода ветки, не подтверждение работающего продакшена.

## Локальный запуск

<<<<<<< HEAD
Из корня репозитория создайте виртуальное окружение Python 3.11 и активируйте его. Скопируйте `.env.example` в `.env` только при первом запуске, не перезаписывая существующий файл. Пустых значений из примера достаточно для запуска API, демонстрационной базы и интерфейса без ASR.
=======
Для отдельного запуска **блока 3 (анализ диалога)** см. [инструкцию CLI](BLOCK3_RUN.md), [архитектуру](SKYNET_ARCHITECTURE.md#3-анализ-диалога) и [результаты двух сквозных прогонов GLM](BLOCK3_EVAL.md). Команды FastAPI ниже запускают шаблон приложения, а не этот эксперимент.

Из корня репозитория создайте виртуальное окружение Python 3.11 и активируйте его. Скопируйте `.env.example` в `.env`. Пустых значений из примера достаточно для запуска базового API и интерфейса.
>>>>>>> origin/dima_a1_blok3

```sh
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# Linux: source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn api.main:app --env-file .env --host 0.0.0.0 --port 8000
```

Во втором терминале запустите Vite с Node.js 20.19+ или 22.12+ и откройте адрес из его вывода. Vite проксирует `/health` и `/api` на локальный FastAPI.

```sh
cd frontend
npm ci
npm run dev
```

Для запуска приложения, PostgreSQL и миграций выполните из корня репозитория:

```sh
docker compose up --build -d
```

<<<<<<< HEAD
Интерфейс доступен на `http://127.0.0.1:8000`. [Контракт БД и настройки Compose](api/db/README.md).

### Физическая модель БД

PostgreSQL хранит версии транскриптов, пословные таймкоды, результаты анализа, решения ревью и версии писем. Записи MP3 хранятся в RustFS S3. [Описание физической модели и ERD](api/db/README.md#физическая-модель-предметной-области).

### Интерфейс анализа звонков SkyNet

Журнал `/calls` показывает записи с поиском, фильтром по статусу и страницами по 15 звонков. Каждый звонок открывается по адресу `/calls/:id`. Синтетический пример `/calls/demo` содержит два голоса, таймкоды предложений и замечания. Поиск и страница журнала сохраняются при возвращении из карточки в пределах открытой вкладки.

MP3 и WAV принимаются до 30 МиБ на файл. WAV преобразуется в MP3 в браузере. Записи сохраняются в закрытом RustFS S3. Три публичные записи открываются сразу. Остальные записи и загрузка доступны после ввода кода. Поиск применяется к загруженным страницам журнала. История чата и настройки, включая ключ LLM-провайдера, хранятся до перезагрузки страницы. Персональные учётные записи и отправка обратной связи ожидают серверных интеграций.

`analyzeCall` и `askAboutCall` в `frontend/src/calls/call-data.ts` — точки подключения серверного анализа, транскрипции и чата. Сейчас первая вызывается при добавлении записи и сообщает, что сервис недоступен, а вторая отвечает по готовым данным демонстрационного звонка. В технических настройках доступны пресеты RouterAI и Yandex AI Studio, а также собственный API. Эти параметры пока задают конфигурацию прототипа.

Общие компоненты импортируются из `frontend/src/components/ui/index.ts`. Плеер, экран звонка и диалоги настроек и чата лежат в `frontend/src/calls/`.

```tsx
import { Button, Card, CardContent, CardHeader, CardTitle, Container } from './components/ui'

<Container className="py-6">
  <Card>
    <CardHeader>
      <CardTitle>Проверка ответа</CardTitle>
    </CardHeader>
    <CardContent>
      <Button onClick={runCheck}>Запустить проверку</Button>
    </CardContent>
  </Card>
</Container>
```

Общие цвета, шрифты и тени заданы в `frontend/src/styles.css`. Браузерный MP3-кодировщик — [@breezystack/lamejs](https://github.com/shijinyu/lamejs) под LGPL-3.0, он собирается в отдельный Web Worker.
=======
Общие цвета, шрифты и тени заданы в `frontend/src/styles.css`; рабочий экран использует палитру исходного шаблона.
>>>>>>> origin/dima_a1_blok1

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
| `DATABASE_URL` | SQLAlchemy URL. По умолчанию SQLite `sqlite:///./data/skynet.db`; для команды используйте PostgreSQL URL. |
| `SEED_DEMO_DATA` | Добавлять ли учебные диалоги при первом запуске (по умолчанию `true`). Шесть тарифов добавляются при пустой таблице независимо от флага. |
| `REDIS_URL` | Redis для очереди `audio`. Если пусто, загрузки сохраняются без фоновой транскрибации. |
| `BLOCK1_ASR_DIR`, `BLOCK1_DIAR_DIR` | Полные локальные каталоги CTranslate2 large-v3-turbo и pyannote Community-1; диаризация нужна для `mixed`. |
| `ASR_MODEL` | Только legacy ASR для `mixed`, например `small`; может скачивать веса. Для Блока 1 оставьте пустым. `ASR_DEVICE`, `ASR_COMPUTE_TYPE`, `ASR_LANGUAGE` относятся только к legacy. |
| `LOCAL_AUDIO_DIR` | Локальная папка для записей, по умолчанию `data/audio`. |
| `BLOCK1_JOB_TIMEOUT_SECONDS` | Таймаут RQ: по умолчанию и минимум 3300 с, максимум 7200 с. |
| `BLOCK1_PROCESSING_LEASE_SECONDS` | Срок владения задачей: по умолчанию и минимум таймаут RQ + 300 с, максимум 8000 с. |
| `TELEGRAM_BOT_TOKEN` | Токен для polling. Пустое значение отключает бота. |
| `S3_ENDPOINT` | URL S3 API RustFS со схемой. |
| `S3_ACCESS_KEY`, `S3_SECRET_KEY` | Ключи доступа к RustFS. |
| `S3_BUCKET` | Имя бакета, например `team-datasets`. |
| `RECORDINGS_ACCESS_TOKEN` | Случайный код длиной от 24 символов для просмотра закрытых записей и загрузки аудио. |
| `S3_ARTIFACT_KEY` | Ключ объекта внутри бакета, например `my-slug/models/model.onnx`. Пустое значение отключает загрузку при старте. |
| `S3_ARTIFACT_PATH` | Локальный путь, по умолчанию `artifacts/model`. Для повторного использования файла после пересоздания контейнера подключите том с правом записи для UID `10001`. |
| `NOTIFY_URL` | В командной среде используйте `https://notify.ddbaseai.ru/api/event`, как в `.env.example`. Без настройки клиент использует базовый URL `https://ddbaseai.ru` и добавляет `/api/event`. |
| `NOTIFY_API_KEY` | Bearer-ключ для отправки событий. |

## Блок 1: фоновая транскрибация

<<<<<<< HEAD
**Блок 4:** [как подключить политику к блоку 3 и форме комментария сотрудника](docs/BLOCK4_INTEGRATION.md).

## Блок 5: проверка фактов

[Как использовать блок 5](docs/BLOCK5.md): получить версионированный снимок источников, запустить внутренний `/fact` и подключить блок 3. Сервис работает с локальным Markdown без БД, индекса и обращения к сайту; проверка через RouterAI платная. Это отдельный сервис, не часть описанного выше деплоя.

=======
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
>>>>>>> origin/dima_a1_blok1
