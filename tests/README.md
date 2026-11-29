# Независимые поведенческие тесты FINAL_SPEC v1.1, D1–D8

Запуск из корня checkout:

```powershell
& "C:\Users\ddstu\AppData\Local\Temp\opencode\final-env\Scripts\python.exe" -B -m pytest tests -q -p no:cacheprovider
```

Требуется уже запущенный **одноразовый PostgreSQL 16** на `127.0.0.1:55437`,
пользователь `finalqa`, trust. Фикстура не запускает сервер, не устанавливает
пакеты, не читает `.env` и не подключается к продуктовой БД. На каждую pytest-сессию
создаётся случайная БД `final_tests_<uuid>`, удаляемая в `finally`.
`call_qa` создаётся как у `FLYWAY_DEFAULT_SCHEMA`, затем применяются локальные
`api/db/migrations/V*.sql` по порядку. Если кластерная роль
`skynet_tariff_reader` уже существует, только её три CREATE/ALTER-оператора V006
опускаются; существующая роль не изменяется и не удаляется.

HTTP проходит через настоящий `api.main.create_app()`/TestClient. PostgreSQL не
замокан. Объектное хранилище подменено на `api.recordings.storage()`;
при наличии локального alias worker подменяется и `core.workspace_jobs.storage`.
Название бакета `team-datasets` нужно существующему public allowlist, но объектов
в реальном бакете тесты не касаются. Python TCP закрыт для внешних адресов;
для libpq дополнительно проверяется назначение подключения. Исключение —
внутренняя реализация Windows `socketpair` для event loop, не HTTP-сервер.

## Покрытие

| Файл | Проверяемое поведение |
|---|---|
| `test_recordings_compatibility.py` | Старый raw upload, сессия/cookie, allowlist, закрытые записи, курсор, полные байты и Range, ошибки S3 |
| `test_workspace_http.py` | Приватность всех workspace-маршрутов, S3 existence, отдельный PG bridge, операторы/папки независимо от страниц, валидация, ревизии, конфликтующие и точные повторы, конкуренция, независимые звонки, restart, отказ PG indexing без ложного успеха |
| `test_chat_intents.py` | Русские запросы этапов, явный stage, уточнение, pending policy, отсутствие публикации от общей сессии, отсутствие результатов из сообщений |
| `test_workspace_worker.py` | Начальный ASR после assigned upload, один claim, последовательность и reuse этапов, ошибки/артефакты, snapshot pin, live lease/expiry fencing, отсутствие B4/B5, policy outbox, независимость звонков, server-assigned version, CLI `--once` |
| `test_review_decisions.py` | Ссылки на реплики, поздний ответ о цене, подтверждение адреса внутри вопроса, accept/edit/reject, атомарная feedback, версии решений, повторы, CAS, feedback-only rerun |

Worker импортируется лениво **после успешной загрузки и содержательной HTTP
проверки workspace**. Отсутствующий workspace на baseline даёт assertion failure,
а не ошибку импорта при collection. Проверки ожидаемого 404 сначала подтверждают
существование маршрута на настоящей записи, чтобы отсутствующий маршрут не давал
ложного PASS.

`restart_probe.py` запускается отдельным Python-процессом: уточнение не может
сохраниться только в globals приложения. `worker_cli_probe.py` выполняет публичный
модуль через `runpy` с аргументом `--once` и запретом внешнего TCP. Проверка CLI
использует уже пустую очередь, поэтому не вызывает production ML-адаптеры.
`pg_faults.py` ставит кратковременные fault-триггеры только в additive namespace
внутри случайной БД; нормализованные `call_qa`/`tariff_tool` не меняются.

## Границы доказательства

- `Execute` — детерминированный double ровно D8 stage seam. Его ответы **не**
  доказывают точность ASR/эмоций/анализа или доступность реальных моделей.
  Синтетические байты upload достаточны существующему MP3-header validator,
  но не являются датасетом для декодера/распознавания.
- Проверки цитат доказывают сохранение/ревью переданных доказательств, а не то,
  что реальная модель самостоятельно правильно разобрала два контрольных кейса.
- Нет браузерной проверки основного UI, UI seek/unassigned view или production
  сборки: этот набор использует in-process HTTP и не добавляет вторую UI-систему.
  Это отдельное необходимое доказательство при сборке кандидата.
- Нет проверки живого B4, trusted policy dispatch/ambiguous upstream ack,
  платных моделей, Compose deployment или shared S3. Для repair/reindex нет
  закреплённого публичного API в D1–8; неизвестный маршрут тесты не изобретают.
- Expiry/fencing проверяется блокировкой callback, lease 1 секунда и ожиданием
  1.2 секунды; тест не подменяет часы и не редактирует внутренние lease-таблицы.
- Полный GREEN/branch coverage новых модулей возможен только на реализации;
  baseline RED не считается прохождением worker/review/clarification-сценариев.
