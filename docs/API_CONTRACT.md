# Контракт фронтенда

API и React доступны с одного origin. OpenAPI доступен на /docs.

| Запрос | Назначение |
|---|---|
| GET /api/calls/access | Признаки доступности и авторизации. |
| POST /api/calls/session | Открывает общее пространство руководителя по полю code. |
| POST /api/calls/workspace | Открывает пространство браузера и устанавливает подписанную cookie. |
| POST /api/calls | Принимает тело audio/mpeg и заголовки X-Recording-Name, X-Recording-Duration, X-Recording-Converted. Возвращает карточку с ID и статусом. |
| GET /api/calls | Список доступных записей с пагинацией. У обработанных новым воркером записей pipelineStatus содержит текущий статус. |
| GET /api/calls/{id} | Запрашивается до завершения обработки. analysis.status принимает processing, ready, error или unavailable для записей без сохранённого результата. В ready доступны summary, findings, transcript, история решений reviewHistory и спорные эпизоды pending. Время реплик в секундах. |
| GET /api/calls/{id}/audio | Поток MP3 с поддержкой Range. |
| POST /api/calls/{id}/policy-feedback | Общий руководитель передаёт finding_index (индекс с нуля в исходном отчёте) и comment. Сервер закрепляет звонок и исходную версию политики. |
| GET /api/review/operators, POST /api/review/operators/import | Список операторов и импорт из CSV. |
| GET, PUT /api/review/calls/{id} | Загрузка разбора и сохранение черновика руководителя. |
| PATCH /api/review/calls/{id}/annotations | Добавление и снятие пометок, отмена и восстановление замечаний. |
| POST /api/review/calls/{id}/send | Отправляет сохранённое письмо с PDF и, по выбору, с записью. |
| POST /api/review/calls/{id}/chat | Действия руководителя с конспектом, замечаниями и обратной связью. |
| GET /api/review/calls/{id}/report.pdf | PDF для сотрудника. |

Приватные маршруты отдельных блоков описаны в [интеграции политики](BLOCK4_INTEGRATION.md), [контракте фактов](BLOCK5.md), [конспекте](BLOCK6.md) и [отчёте для сотрудника](BLOCK7_SPEC.md).

`GET /api/calls/{id}/block1` возвращает исходную расшифровку с ролями, словами и таймкодами в миллисекундах. До окончания ASR сервер отвечает 202, при сбое ASR — 409. Успешная расшифровка доступна и при последующем сбое LLM.
