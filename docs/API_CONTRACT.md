# Контракт API

## GET /health

Возвращает HTTP 200, когда приложение завершило запуск.

```json
{"status": "ok", "bot_enabled": false}
```

`bot_enabled` равен `true`, пока выполняется фоновая задача Telegram polling.

## POST /api/predict

Передайте тело с `Content-Type: application/json`.

```json
{"text": "Привет, TemplateUniversal!"}
```

Поле `text` содержит от 1 до 4000 символов после удаления пробелов по краям. Для некорректного тела FastAPI возвращает HTTP 422. Стартовый движок возвращает входной текст.

```json
{"result": "Привет, TemplateUniversal!"}
```

Интерактивная спецификация OpenAPI доступна по пути `/docs`.
