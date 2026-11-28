# SkyNet QA

Прототип рабочего места руководителя поддержки SkyNet. В очереди видны завершённые разговоры и приоритетные эпизоды; руководитель проверяет транскрипт с таймкодами, принимает, уточняет или снимает замечания и сохраняет итоговую обратную связь оператору. В интерфейсе также есть тарифы из задания, проверка покрытия (если внесены адресные данные) и помощник для пересборки выжимки.

Первый запуск создаёт локальную SQLite-базу `data/skynet.db` и добавляет два учебных диалога и шесть тарифов. Базовый анализ и чат работают локально как демонстрационная логика, без внешней LLM. Для распознавания аудио worker использует RouterAI `openai/gpt-audio-mini`, если настроены ключ RouterAI и Redis; локальный `faster-whisper` остаётся запасным вариантом. Распознанные роли и таймкоды являются черновыми и требуют проверки руководителем. Эмоции остаются неопределёнными до подключения отдельной модели.

## Локальный запуск

Из корня репозитория создайте виртуальное окружение Python 3.11 и активируйте его. Скопируйте `.env.example` в `.env`. Пустых значений из примера достаточно для запуска API, демонстрационной базы и интерфейса.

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

Для проверки того же образа, который собирает Dokploy, выполните из корня репозитория:

```sh
docker build -t template-universal .
docker run --rm --env-file .env -p 8000:8000 template-universal
```

Общие цвета, шрифты и тени заданы в `frontend/src/styles.css`; рабочий экран использует палитру исходного шаблона.

## Деплой в Dokploy на Ubuntu 24.04

1. В проекте **Hackathons** создайте **Application**, подключите Git-репозиторий и выберите ветку хакатона.
2. Выберите **Build Type → Dockerfile**, укажите `Dockerfile` в корне репозитория и корневой build context `.`. Оставьте стандартную команду запуска образа.
3. В **Environment** задайте `APP_ENV=production`. Для Web/API оставьте `TELEGRAM_BOT_TOKEN` пустым. При использовании RustFS и уведомлений перенесите нужные значения из таблицы ниже. Ключи храните в Dokploy.
4. Если нужен Telegram-бот, задайте токен и в **Advanced → Cluster Settings** установите **Replicas** в `1`. Добавьте сеть `bridge` в настройках сети приложения в Cluster Settings на командном VPS и сохраните `dokploy-network` для Traefik. Убедитесь, что для `bridge` включён IPv6 и у VPS есть IPv6-маршрут наружу. Название или доступность сетевого раздела зависят от версии Dokploy. Сверьте текущую конфигурацию VPS, если интерфейс не позволяет выбрать `bridge` для Swarm-сервиса. [Сети Dokploy](https://docs.dokploy.com/docs/core/networks) · [IPv6 в Docker](https://docs.docker.com/engine/daemon/ipv6)
5. Направьте DNS-запись `<slug>.ddbaseai.ru` на VPS. В **Domains** добавьте хост `<slug>.ddbaseai.ru`, задайте **Container Port** `8000` и включите HTTPS с Let's Encrypt. [Настройки доменов Dokploy](https://docs.dokploy.com/docs/core/domains)
6. Нажмите **Deploy**. Проверьте логи и откройте `https://<slug>.ddbaseai.ru/health`. Затем откройте главную страницу и отправьте тестовый запрос. При включённом боте дополнительно проверьте `/start` в Telegram.

## Переменные окружения

| Переменная | Назначение |
| --- | --- |
| `APP_ENV` | Метка среды. В примере `development`, в Dokploy задайте `production`. |
| `DATABASE_URL` | SQLAlchemy URL. По умолчанию SQLite `sqlite:///./data/skynet.db`; для команды используйте PostgreSQL URL. |
| `SEED_DEMO_DATA` | Добавлять ли учебные данные при первом запуске (по умолчанию `true`). |
| `REDIS_URL` | Redis для очереди аудио. Если пусто, загрузки сохраняются без фоновой транскрибации. |
| `ROUTERAI_API_KEY` | Ключ RouterAI. При наличии worker отправляет аудио в `openai/gpt-audio-mini`. Храните ключ только в окружении сервера или локальном `.env`. |
| `ROUTERAI_BASE_URL` | Базовый адрес API RouterAI; по умолчанию `https://routerai.ru/api/v1`. |
| `ROUTERAI_ASR_MODEL` | Модель распознавания; по умолчанию `openai/gpt-audio-mini`. |
| `ASR_MODEL` | Размер/имя модели `faster-whisper`, например `small`; используется, если `ROUTERAI_API_KEY` не задан. Worker скачивает веса при первом старте. Для локального запуска нужен FFmpeg. |
| `LOCAL_AUDIO_DIR` | Локальная папка для записей, по умолчанию `data/audio`. |

### Фоновая транскрибация (опционально)

Запустите Redis командой `docker compose up -d redis`, задайте `REDIS_URL=redis://localhost:6379/0` и `ROUTERAI_API_KEY` (опционально — `ROUTERAI_ASR_MODEL`). FFmpeg должен быть установлен локально; он уже включён в Docker-образ. Затем запустите API и отдельный worker командой `python -m pipelines.worker`. Аудио нормализуется в WAV и отправляется RouterAI. В очередь попадут файлы до 100 МБ. Worker сохраняет реплики с ориентировочными таймкодами и ролью, только если её удалось определить по разговору; эмоции не выводятся. Руководителю нужно сверить расшифровку и метки с записью. Если RouterAI не настроен, можно использовать локальный `faster-whisper`: установите `requirements-audio.txt` и задайте `ASR_MODEL=small`.
| `TELEGRAM_BOT_TOKEN` | Токен для polling. Пустое значение отключает бота. |
| `S3_ENDPOINT` | URL S3 API RustFS со схемой. |
| `S3_ACCESS_KEY`, `S3_SECRET_KEY` | Ключи доступа к RustFS. |
| `S3_BUCKET` | Имя бакета, например `team-datasets`. |
| `S3_ARTIFACT_KEY` | Ключ объекта внутри бакета, например `my-slug/models/model.onnx`. Пустое значение отключает загрузку при старте. |
| `S3_ARTIFACT_PATH` | Локальный путь, по умолчанию `artifacts/model`. Для повторного использования файла после пересоздания контейнера подключите том с правом записи для UID `10001`. |
| `NOTIFY_URL` | В командной среде используйте `https://notify.ddbaseai.ru/api/event`, как в `.env.example`. Без настройки клиент использует базовый URL `https://ddbaseai.ru` и добавляет `/api/event`. |
| `NOTIFY_API_KEY` | Bearer-ключ для отправки событий. |

См. [контракт API](docs/API_CONTRACT.md) и [архитектуру](docs/ARCHITECTURE.md).
