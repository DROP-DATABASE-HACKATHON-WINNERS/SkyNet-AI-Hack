# SkyNet QA

Рабочее место руководителя для разбора записей звонков. Семь блоков и их входы и выходы описаны в [архитектуре решения](SKYNET_ARCHITECTURE.md).

## Запуск из корня

1. Скопируйте `.env.example` в `.env`. Задайте доступ к RustFS (S3_ENDPOINT, S3_ACCESS_KEY, S3_SECRET_KEY, S3_BUCKET), RECORDINGS_ACCESS_TOKEN длиной от 24 символов, ROUTERAI_API_KEY и настройки GPT блока 3.
2. На Linux-хосте с Docker Compose 2.30+, NVIDIA GPU и NVIDIA Container Toolkit положите локальные модели в каталог SKYNET_MODEL_DIR (по умолчанию models). Подкаталоги asr, diar и emotion содержат соответственно CTranslate2 large-v3-turbo, полный pyannote Community-1 и HuBERT DUSHA. Для проверки фактов загрузите [снимок блока 5](docs/BLOCK5.md) в data/block5.
3. Выполните `docker compose up --build -d`. Интерфейс доступен на http://127.0.0.1:8000. Проверить состояние можно командами `docker compose ps` и `docker compose logs audio_worker`.

Обычный MP3 обрабатывается как смесь. Для известной раздельной стереозаписи настройте BLOCK1_MODE=separate и BLOCK1_LEFT_ROLE=operator или customer у воркера. Ключ редактора общей политики задаётся через BLOCK4_EDITOR_TOKEN. Для общих записей и правок политики нажмите «Вход руководителя» до загрузки файла и введите RECORDINGS_ACCESS_TOKEN. Отправка письма использует FEEDBACK_SERVICE_TOKEN и параметры SMTP.

[Связи сервисов](docs/ARCHITECTURE.md) · [Контракт UI](docs/API_CONTRACT.md). В файлах BLOCK*_RUN и BLOCK*_EVAL описаны автономные эксперименты отдельных блоков. CI запускается на pull request в main. Исполняемые проверки лежат в .github_template/check.sh, точка входа GitHub Actions — .github/workflows/ci.yml.
