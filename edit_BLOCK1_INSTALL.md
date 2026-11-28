Edit File/Path: SkyNet-AI-Hack/docs/BLOCK1_INSTALL.md
============================================================

+ # Блок 1: установка на другом ПК
+ 
+ Инструкция для **Windows x64, PowerShell, Python 3.11** и ветки `dima_a1_blok1`. API, очередь и обработчик запускаются на одном ПК. Выберите режим **до** установки тяжёлых зависимостей:
+ 
+ | Что нужно | Что установить |
+ |---|---|
+ | Открыть приложение и работать с ручной расшифровкой | Git, Python и базовые зависимости. Для веб-интерфейса — Node.js 22.12+; для `/docs` он не нужен. Redis, GPU, модели и аккаунт Hugging Face не требуются. |
+ | Распознавать записи автоматически | Дополнительно: NVIDIA GPU с поддержкой CUDA, совместимый драйвер, `ffmpeg` и `ffprobe` в `PATH`, Redis 7 и локальные веса. Для смешанных голосов требуется доступ к модели Community-1. |
+ 
+ **Проверенная конфигурация, не минимальные требования:** RTX 4070 Laptop с 8 ГБ видеопамяти и около 32 ГБ ОЗУ. Минимальный объём памяти на другой машине не определён. Предусмотрите свободное место под CUDA-пакеты, их кэш, веса, временные файлы и записи. У рабочего Блока 1 **нет CPU-режима**: если CUDA недоступна, используйте ручную расшифровку. Поддержка автоматического режима на AMD, Apple Silicon и CPU-only в этой ветке не проверена. Корневой Docker-образ запускает Web/API, но не заменяет GPU-обработчик.
+ 
+ ## 1. Скачать именно ветку с реализацией
+ 
+ ```powershell
+ git clone --branch dima_a1_blok1 --single-branch https://github.com/DROP-DATABASE-HACKATHON-WINNERS/SkyNet-AI-Hack.git
+ Set-Location SkyNet-AI-Hack
+ git branch --show-current
+ py -3.11 -m venv .venv
+ .\.venv\Scripts\python.exe -m pip install -r requirements.txt
+ if (-not (Test-Path .env)) { Copy-Item .env.example .env }
+ ```
+ 
+ Дальнейшие команды выполняйте **из корня этой копии**. Активация `.venv` не обязательна. Не копируйте с другого ПК готовую `.venv`, личный `.env`, токены или базу звонков. Для ручного режима оставьте `REDIS_URL`, `BLOCK1_ASR_DIR` и `ASR_MODEL` пустыми и переходите к запуску API в шаге 3.
+ 
+ ## 2. Дополнительно для автоматической транскрипции
+ 
+ Проверьте, что `nvidia-smi` видит видеокарту, а `ffmpeg -version` и `ffprobe -version` работают в PowerShell. Затем установите проверенную CUDA-сборку, не CPU-сборку:
+ 
+ ```powershell
+ .\.venv\Scripts\python.exe -m pip install torch==2.8.0 torchaudio==2.8.0 --index-url https://download.pytorch.org/whl/cu128
+ .\.venv\Scripts\python.exe -m pip install -r requirements-block1.txt
+ .\.venv\Scripts\python.exe -m pip check
+ $env:PATH = "$(Resolve-Path '.venv\Lib\site-packages\torch\lib');$env:PATH"
+ .\.venv\Scripts\python.exe -c "import torch, ctranslate2; print(torch.__version__, torch.cuda.is_available(), ctranslate2.get_cuda_device_count())"
+ ```
+ 
+ Ожидаются версия с `+cu128`, `True` и хотя бы одно устройство. При `False`, `0` или ошибке DLL сначала проверьте драйвер, сборку PyTorch и доступность библиотек CUDA 12/cuBLAS и cuDNN 9. Настройка `PATH` действует **только в текущем терминале**.
+ 
+ Скачайте веса один раз, пока есть интернет. Для режима `mixed` войдите в Hugging Face и примите [условия Community-1](https://huggingface.co/pyannote/speaker-diarization-community-1) под тем же аккаунтом. Используйте интерактивный вход; не вставляйте токен в команды, `.env` или Git. Ни тестовые звонки InfoBayAI, ни MMS_FA приложению не нужны.
+ 
+ ```powershell
+ .\.venv\Scripts\hf.exe auth login
+ .\.venv\Scripts\hf.exe download mobiuslabsgmbh/faster-whisper-large-v3-turbo --revision 0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf --local-dir data/models/asr
+ .\.venv\Scripts\hf.exe download pyannote/speaker-diarization-community-1 --revision 3533c8cf8e369892e6b79ff1bf80f7b0286a54ee --local-dir data/models/diar
+ ```
+ 
+ Для **только `separate`** достаточно публичной ASR-модели: вход и загрузку Community-1 можно пропустить. Для ПК без интернета заранее подготовьте пакеты, Redis и **полные** разрешённые снимки моделей на совместимой машине. Одного `config.yaml` или Git LFS-указателей недостаточно. При переносе соблюдайте лицензии: [ASR](https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo), [Community-1, CC BY 4.0](https://huggingface.co/pyannote/speaker-diarization-community-1). Во время распознавания worker ничего не скачивает.
+ 
+ В уже созданном `.env` **измените существующие строки**, не добавляя вторые копии ключей:
+ 
+ ```dotenv
+ DATABASE_URL=sqlite:///./data/skynet.db
+ LOCAL_AUDIO_DIR=data/audio
+ REDIS_URL=redis://127.0.0.1:6379/0
+ BLOCK1_ASR_DIR=data/models/asr
+ BLOCK1_DIAR_DIR=data/models/diar
+ ASR_MODEL=
+ HF_HUB_OFFLINE=1
+ TRANSFORMERS_OFFLINE=1
+ ```
+ 
+ ## 3. Запустить и проверить
+ 
+ 1. **Очередь** (только для автоматического режима). Если установлен Docker с Compose: `docker compose up -d redis`, затем `docker compose exec redis redis-cli ping` → `PONG`. Вместо Docker подходит доступный локальный Redis 7, например в WSL2: адрес и номер БД в `.env` должны совпадать у API и worker. База приложения для этого сценария — SQLite, контейнер PostgreSQL не требуется.
+ 2. **API**, в первом терминале: `.\.venv\Scripts\python.exe -m uvicorn api.main:app --env-file .env --host 127.0.0.1 --port 8000`. Откройте `http://127.0.0.1:8000/docs`. Ответ `/health` проверяет БД, **не** очередь и модели.
+ 3. **Worker**, во втором терминале из того же корня. Без этого процесса API принимает файлы, но не распознаёт их:
+ 
+    ```powershell
+    $env:PATH = "$(Resolve-Path '.venv\Lib\site-packages\torch\lib');$env:PATH"
+    .\.venv\Scripts\python.exe -m dotenv -f .env run --override -- .\.venv\Scripts\python.exe -m pipelines.worker
+    ```
+ 
+ 4. **Интерфейс** (по желанию), в третьем терминале: `Set-Location frontend`, `npm ci`, `npm run dev`. Откройте локальный URL, напечатанный Vite.
+ 
+ **Проверка на новом ПК:** в `/docs` вызовите `POST /api/calls` с коротким WAV, на котором слышна речь. Оставьте `transcript` пустым, `transcript_mode=mixed`, `left_role=unknown`. Скопируйте `id` из ответа `201`, проверьте `GET /api/calls/{id}` и дождитесь `block1_status=ready`. Затем `GET /api/calls/{id}/block1` должен вернуть `200`, `version=block1-v1` и реплики со словами. Для проверки `separate` повторите загрузку с настоящим стереозвонком, указав роль левого канала **только если она известна**. В ручном режиме, наоборот, передайте текст: `/block1` для такой записи ожидаемо вернёт `404`.
+ 
+ ## Ограничения и диагностика
+ 
+ | Ситуация | Что это значит и что делать |
+ |---|---|
+ | Загрузка файла | MP3, WAV, M4A, Ogg или WebM; до **100 МиБ на файл**, до **30 минут**, один аудиопоток с 1–2 каналами. В batch — до 30 **отдельных звонков**. Некоторые M4A не читаются потоково: преобразуйте в PCM WAV, сохранив исходные каналы. |
+ | Как выбрать режим | `mixed` — моно или стерео с одной и той же смесью. `separate` — один стереофайл, в котором каждый канал содержит свою сторону разговора. Два файла в batch не объединяются. |
+ | Роль `unknown`, время `null` | Голос и бизнес-роль — разные вещи. На тестовых звонках определение ролей в смеси не подтвердилось. Слово с ненадёжным временем остаётся в тексте, но по нему нельзя перемотать запись. [Измерения и ограничения качества](ML/BLOCK1_EVALUATION.md). |
+ | HF вернул `401` / `403` | Проверьте `hf auth whoami`, права токена на чтение gated-модели и принятие условий тем же аккаунтом. Загрузку выполняйте в online-терминале, не через команду запуска offline-worker. |
+ | Долго `queued` или статус `awaiting` | Проверьте `PONG`, адрес Redis и что worker слушает очередь `audio`. API и worker должны видеть одну БД, одну папку аудио и согласованные настройки из `.env`. |
+ | `failed`, а `/block1` отвечает `404` | Прочитайте `processing_error` в `GET /api/calls/{id}`. Проверьте пути моделей, CUDA/DLL, FFmpeg и соответствие каналов выбранному режиму. После исправления загрузите новый звонок: отдельного публичного ASR retry нет. |
+ 
+ API не включает пользовательскую аутентификацию. Оставьте API и Redis привязанными к loopback; это инструкция для одного ПК, не для публикации сервиса в интернет. Для других схем развёртывания см. [README](../README.md) и [контракт API](API_CONTRACT.md).

 Первый запуск создаёт локальную SQLite-базу `data/skynet.db` и добавляет два учебных диалога и шесть тарифов. Базовый анализ и чат работают локально как демонстрационная логика, без внешней LLM. В ветке `dima_a1_blok1` реализована опциональная интеграция Блока 1: локальные ASR и диаризация через Redis/RQ; роли назначаются консервативно, эмоции остаются `unknown`. Это описание кода ветки, не подтверждение работающего продакшена.
 
 ## Локальный запуск
 
+ На новом компьютере начните с [инструкции по установке Блока 1 с требованиями и ограничениями](docs/BLOCK1_INSTALL.md). В ней отдельно описаны ручной режим без GPU и проверка автоматического распознавания на коротком звонке.
+ 
 Из корня репозитория создайте виртуальное окружение Python 3.11 и активируйте его. Скопируйте `.env.example` в `.env` только при первом запуске, не перезаписывая существующий файл. Пустых значений из примера достаточно для запуска API, демонстрационной базы и интерфейса без ASR.
 
 ```sh
 python -m venv .venv

