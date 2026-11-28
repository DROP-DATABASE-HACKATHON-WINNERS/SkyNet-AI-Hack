# TemplateUniversal

Стартовый шаблон хакатонного сервиса. Приложение FastAPI слушает порт `8000` и обслуживает React SPA. Telegram-бот и загрузка артефакта из RustFS включаются переменными окружения.

## Локальный запуск

Из корня репозитория создайте виртуальное окружение Python 3.11 и активируйте его. Скопируйте `.env.example` в `.env`. Пустых значений из примера достаточно для запуска базового API и интерфейса.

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
| `TELEGRAM_BOT_TOKEN` | Токен для polling. Пустое значение отключает бота. |
| `S3_ENDPOINT` | URL S3 API RustFS со схемой. |
| `S3_ACCESS_KEY`, `S3_SECRET_KEY` | Ключи доступа к RustFS. |
| `S3_BUCKET` | Имя бакета, например `team-datasets`. |
| `RECORDINGS_ACCESS_TOKEN` | Случайный код длиной от 24 символов для просмотра закрытых записей и загрузки аудио. |
| `S3_ARTIFACT_KEY` | Ключ объекта внутри бакета, например `my-slug/models/model.onnx`. Пустое значение отключает загрузку при старте. |
| `S3_ARTIFACT_PATH` | Локальный путь, по умолчанию `artifacts/model`. Для повторного использования файла после пересоздания контейнера подключите том с правом записи для UID `10001`. |
| `NOTIFY_URL` | В командной среде используйте `https://notify.ddbaseai.ru/api/event`, как в `.env.example`. Без настройки клиент использует базовый URL `https://ddbaseai.ru` и добавляет `/api/event`. |
| `NOTIFY_API_KEY` | Bearer-ключ для отправки событий. |

См. [контракт API](docs/API_CONTRACT.md) и [архитектуру](docs/ARCHITECTURE.md).

**Блок 4:** [как подключить политику к блоку 3 и форме комментария сотрудника](docs/BLOCK4_INTEGRATION.md).

## Блок 5: проверка фактов

[Как использовать блок 5](docs/BLOCK5.md): получить версионированный снимок источников, запустить внутренний `/fact` и подключить блок 3. Сервис работает с локальным Markdown без БД, индекса и обращения к сайту; проверка через RouterAI платная. Это отдельный сервис, не часть описанного выше деплоя.

