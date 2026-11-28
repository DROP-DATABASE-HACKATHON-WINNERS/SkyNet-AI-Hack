# База данных SkyNet

PostgreSQL 17 хранит звонки, результаты пайплайна и историю ревью в схеме `call_qa`. PostgreSQL и запуск миграций вынесены в отдельные сервисы Docker Compose. MP3 хранится в RustFS S3, в БД хранится постоянный URI объекта.

## Локальный запуск

Из корня репозитория с Docker Compose v2.24 или новее:

```sh
docker compose up --build -d
```

Compose поднимает PostgreSQL, применяет миграции через Flyway и запускает приложение после успешного завершения миграций. Интерфейс доступен на `http://127.0.0.1:8000`, проверка API — на `/health`. Порт приложения задаётся через `SKYNET_APP_PORT`. Для автономного запуска только БД и миграций используйте `docker compose -f api/db/compose.yaml up -d`. Оба способа по умолчанию используют один Compose-проект и том базы.

С хоста строка подключения по умолчанию:

```text
postgresql://skynet:skynet_local@127.0.0.1:55432/skynet
```

Из контейнера в сети этого Compose используйте `db:5432`. В SQL используйте имена вида `call_qa.call_recording` или устанавливайте `search_path` при получении соединения. Переменные `SKYNET_DB_PORT`, `SKYNET_DB_NAME`, `SKYNET_DB_USER` и `SKYNET_DB_PASSWORD` переопределяют локальные значения. Имя БД, пользователь и пароль из Compose применяются PostgreSQL при первичной инициализации тома. Порт опубликован только на loopback. Для локальной остановки с сохранением данных:

```sh
docker compose down
```

## Миграции

Flyway записывает версии и контрольные суммы в `call_qa.flyway_schema_history`. После обновления ветки снова выполните `docker compose up --build -d`. Применённые миграции сохраняйте без правок и добавляйте следующий файл `migrations/V008__description.sql`. Для локального просмотра схемы:

```sh
docker compose exec db psql -U skynet -d skynet -c '\\dt call_qa.*'
```

## Физическая модель предметной области

Схема `call_qa` в PostgreSQL 17 связывает оператора и запись звонка с версиями распознавания, результатами анализа и решениями начальника. Аудиофайл находится в RustFS S3. В `call_recording.audio_uri` хранится уникальный URI записи. Текст, пословные таймкоды и результаты доступны по SQL.

ERD разбита на три части. Повторяющиеся имена указывают на одну и ту же таблицу. Диаграммы показывают кардинальности внешних ключей и поля, необходимые для чтения связей. Полный набор столбцов, ограничений и индексов задан в [SQL-миграциях](migrations/).

### Запись, распознавание и эмоции

Оператору соответствуют записи звонков. У записи могут быть несколько запусков и несколько версий транскрипта. Предложения содержат исходный текст с пунктуацией, а слова отдельно хранят порядок и интервалы в миллисекундах. Трек эмоций относится к версии транскрипта и содержит интервалы для каждой роли. Интерфейс строит закладки непосредственно по этим интервалам.

```mermaid
erDiagram
    operator ||--o{ call_recording : has
    call_recording ||--o{ pipeline_run : processes
    pipeline_run o|--o{ pipeline_run : retries_as
    transcript o|--o{ pipeline_run : asr_checkpoint
    emotion_track o|--o{ pipeline_run : emotion_checkpoint
    call_recording ||--o{ transcript : has
    transcript ||--o{ utterance : contains
    utterance ||--o{ sentence : contains
    sentence ||--o{ word : contains
    transcript ||--o{ emotion_track : has
    emotion_track ||--o{ emotion_span : contains

    operator {
        bigint id PK
        text display_name
        text email
    }
    call_recording {
        bigint id PK
        bigint operator_id FK
        text audio_uri UK
        bytea audio_sha256
        bigint duration_ms
        text region
    }
    pipeline_run {
        bigint id PK
        bigint call_id FK
        bigint transcript_id FK
        bigint emotion_track_id FK
        bigint attempt
        timestamptz lease_until
        bigint parent_run_id FK
        text status
        text stage
        timestamptz created_at
        timestamptz started_at
        timestamptz finished_at
    }
    transcript {
        bigint id PK
        bigint call_id FK
        text asr_version
        timestamptz created_at
    }
    utterance {
        bigint transcript_id PK, FK
        integer ordinal PK
        text speaker
    }
    sentence {
        bigint transcript_id PK, FK
        integer utterance_no PK, FK
        integer ordinal PK
        text body
    }
    word {
        bigint transcript_id PK, FK
        integer ordinal PK
        integer utterance_no FK
        integer sentence_no FK
        text token
        integer char_start
        integer char_end
        bigint start_ms
        bigint end_ms
    }
    emotion_track {
        bigint id PK
        bigint transcript_id FK
        text model_version
    }
    emotion_span {
        bigint id PK
        bigint track_id FK
        text speaker
        text label
        bigint start_ms
        bigint end_ms
    }
```

### Анализ LLM, ошибки и тарифные факты

Запуск может иметь один результат анализа. Анализ фиксирует входной транскрипт, трек эмоций и, если он использовался, снимок каталога. Ошибка может ссылаться на несколько диапазонов слов и несколько тарифных фактов. Составные FK гарантируют, что края диапазона находятся в транскрипте анализа, а тарифное доказательство принадлежит его снимку.

```mermaid
erDiagram
    pipeline_run ||--o| analysis : produces
    transcript ||--o{ analysis : supplies
    emotion_track ||--o{ analysis : supplies
    knowledge_snapshot o|--o{ analysis : used_by
    knowledge_snapshot ||--o{ tariff_fact : contains
    analysis ||--o{ finding : records
    analysis ||--o{ finding_span : pins_transcript
    analysis ||--o{ finding_evidence : pins_snapshot
    finding ||--|{ finding_span : spans
    word ||--o{ finding_span : starts
    word ||--o{ finding_span : ends
    finding ||--o{ finding_evidence : cites
    tariff_fact ||--o{ finding_evidence : supports

    analysis {
        bigint run_id PK, FK
        bigint call_id FK
        bigint transcript_id FK
        bigint emotion_track_id FK
        bigint knowledge_snapshot_id FK
        text llm_version
        text prompt_version
        timestamptz created_at
    }
    knowledge_snapshot {
        bigint id PK
        timestamptz published_at
    }
    tariff_fact {
        bigint id PK
        bigint snapshot_id FK
        text tariff_code
        text fact_key
        jsonb value
        date valid_from
        date valid_until
    }
    finding {
        bigint id PK
        bigint run_id FK
        text category
        text origin
        timestamptz created_at
        numeric severity
        numeric model_confidence
    }
    finding_span {
        bigint finding_id PK, FK
        bigint run_id FK
        bigint transcript_id FK
        integer first_word_no PK, FK
        integer last_word_no PK, FK
    }
    finding_evidence {
        bigint finding_id PK, FK
        bigint fact_id PK, FK
        bigint run_id FK
        bigint snapshot_id FK
    }
```

### Ревью, письмо и правила из правок

Ревизия объединяет решения по ошибкам и фиксирует вход для генерации суммаризации и письма. Каждое сохранение письма создаёт версию `review_output`. Запись доставки относится к конкретной версии. Для опционального RAG правило ссылается на решение, из которого оно выведено, а `analysis_learned_rule` фиксирует правила, переданные модели.

```mermaid
erDiagram
    analysis ||--o{ review_revision : reviewed_in
    review_revision ||--o{ finding_decision : records
    finding ||--o{ finding_decision : decided_in
    review_revision ||--o{ review_output : produces
    review_revision ||--o{ chat_message : provides_context
    review_output ||--o| letter_delivery : queued_as
    review_output o|--o{ chat_message : provides_letter_context
    finding_decision ||--o{ learned_rule : yields
    learned_rule o|--o{ learned_rule : supersedes
    analysis ||--o{ analysis_learned_rule : uses
    learned_rule ||--o{ analysis_learned_rule : supplied_to

    review_revision {
        bigint run_id PK, FK
        integer revision PK
        text reviewer_ref
        timestamptz created_at
    }
    finding_decision {
        bigint run_id PK, FK
        integer revision PK, FK
        bigint finding_id PK, FK
        text decision
    }
    review_output {
        bigint id PK
        bigint run_id FK
        integer revision FK
        integer version
        text summary
        jsonb missed_opportunities
        text letter_body
        timestamptz created_at
    }
    letter_delivery {
        bigint id PK
        bigint output_id FK, UK
        text recipient
        text status
        timestamptz created_at
        timestamptz sent_at
    }
    chat_message {
        bigint id PK
        bigint run_id FK
        integer review_revision FK
        bigint output_version_id FK
        text role
        text body
        timestamptz created_at
    }
    learned_rule {
        bigint id PK
        bigint source_run_id FK
        integer source_revision FK
        bigint source_finding_id FK
        bigint superseded_by FK
        timestamptz created_at
        tsvector search_document
    }
    analysis_learned_rule {
        bigint run_id PK, FK
        bigint rule_id PK, FK
    }
```

Для чтения приложение использует представления `effective_finding` с действующими ошибками, `call_listing` со статусом обработки и взвешенным баллом, `active_learned_rule` с актуальными правилами для поиска. Частичный уникальный индекс разрешает один активный запуск на звонок. Частичный GIN-индекс ускоряет полнотекстовый поиск среди действующих правил.

## Контракт таблиц

| Миграция | Таблицы и представления | Назначение |
|---|---|---|
| V001 | `operator`, `call_recording`, `pipeline_run` | Папки операторов, объекты MP3 и состояние каждого запуска. |
| V001 | `transcript`, `utterance`, `sentence`, `word` | Версии транскриптов, реплики, исходный текст предложений и пословные таймкоды. |
| V001 | `emotion_track`, `emotion_span` | Версия модели эмоций и интервалы по говорящим. |
| V002 | `knowledge_snapshot`, `tariff_fact` | Опубликованные снимки каталога и факты с регионом, периодом действия и источником. |
| V002 | `analysis`, `finding`, `finding_span`, `finding_evidence` | Зафиксированные входы LLM, ошибки, привязки к словам и основания фактических ошибок. |
| V003 | `review_revision`, `finding_decision`, `review_output` | История решений начальника, версии суммаризации и письма. |
| V003 | `letter_delivery`, `chat_message` | Очередь отправки утверждённой версии и чат с привязкой к ревью. |
| V003 | `effective_finding`, `call_listing` | Актуальные ошибки, состояние обработки и взвешенная оценка звонка. |
| V004 | `learned_rule`, `active_learned_rule`, `analysis_learned_rule` | Правила, выведенные из решений начальника, и полнотекстовый поиск среди действующих правил. |
| V005 | Существующие таблицы | Аудит создания анализа и ошибок, SHA-256 записи, родительский запуск, версия письма в чате, уникальность тарифного факта и проверка порядка замены правил. |

| V006 | `tariff_tool.tariff_fact` | Изолированная проекция каталога для роли тарифного tool. |
| V007 | Слова, ошибки, ревью, запуск и тарифный tool | Символьные границы, проверка доказательств, выборка по ревизии и аренда задания. |

## Доступ тарифного tool

Роль `skynet_tariff_reader` имеет `USAGE` на схему `tariff_tool` и `SELECT` на представление `tariff_tool.tariff_fact`. Представление открывает тарифные факты, идентификатор и дату публикации снимка. Исходные таблицы каталога остаются в `call_qa` для импорта и внешних ключей доказательств. Роль tool не имеет доступа к `call_qa` и не может изменять каталог. Стандартные системные метаданные PostgreSQL остаются доступны по правилам СУБД.

Flyway создаёт роль без пароля. После развёртывания задайте пароль интерактивно от имени администратора (для настроек Compose по умолчанию):

```sh
docker compose exec db psql -U skynet -d skynet -c '\password skynet_tariff_reader'
```

Используйте отдельное соединение tool с логином `skynet_tariff_reader` и передавайте пароль через секрет приложения. В контейнерной сети адрес базы — `db:5432`. Backend передаёт в параметризованный запрос ID снимка, тариф, регион и дату звонка, а модель получает результат lookup. Доступ к административному соединению и выполнение произвольного SQL в контракт tool не входят. При добавлении схем с данными пользователей не выдавайте им доступ через `PUBLIC` или членство роли tool в других ролях.

## Запись и чтение по этапам

1. **Загрузка.** Backend записывает MP3 в S3 и создаёт `call_recording` с URI вида `s3://team-datasets/skynet-ai-hack/raw/…` и строку `pipeline_run` в одной транзакции. Backend вычисляет SHA-256 байтов MP3 и передаёт его в `audio_sha256` (32 байта). Для одного оператора одинаковые непустые хеши запрещены. NULL допускается для старых записей. Повторная обработка создаёт новый запуск с `parent_run_id`, если известен предыдущий запуск. На один звонок БД разрешает один активный запуск. Воркер забирает задание через `call_qa.claim_run(ttl)` и сохраняет возвращённый номер попытки.
2. **Текст.** ASR сохраняет транскрипт, реплики, предложения и слова одной транзакцией. У реплик порядок задан `utterance.ordinal`, у предложений внутри реплики — `sentence.ordinal`, у слов сквозной порядок — `word.ordinal`. Точный текст с пунктуацией берётся из `sentence.body`. Время слова — полуоткрытый интервал `[start_ms, end_ms)` от начала единственной дорожки. Диаризация сопоставляет голоса с ролями. При неизвестной роли сохраните `unknown`.
3. **Эмоции и закладки.** Воркер пишет отдельный трек эмоций с интервалами по роли говорящего. Интервалы ролей могут пересекаться. В рамках одной роли модель должна отдавать последовательные интервалы. UI строит закладки из этих интервалов и окрашивает пересекающиеся слова того же говорящего. Настройка показа относится к UI. Backend собирает текст для LLM из предложений, выделяет сильные фрагменты капслоком по порогу приложения и передаёт номера слов. Размечайте исходное предложение по символьным границам слов.
4. **Ошибки и факты.** В `analysis` фиксируются транскрипт, трек эмоций, версии LLM и промпта, ID снимка каталога. Импортёр добавляет снимок и весь набор фактов в одной транзакции. Tool ограничивает lookup этим снимком, тарифом, регионом и датой звонка. Верхняя граница периода исключается. `observed_at` фиксирует дату наблюдения. При недостатке данных на дату звонка tool сообщает об отсутствии подтверждения. Составные ключи проверяют, что границы ошибки принадлежат её транскрипту, а доказательства — снимку анализа. Для ошибок с несколькими фрагментами добавляйте несколько `finding_span`. Обе границы включительные и содержат номера слов. Плеер перематывает к началу первого слова.
5. **Демо и сортировка.** `call_listing` отдаёт один звонок на строку. `processing_status` относится к последнему запуску, `result_run_id` — к последнему успешному анализу. Незавершённый перезапуск сохраняет предыдущий результат доступным. Для папки фильтруйте по `operator_id`, для сортировки используйте `weighted_score DESC NULLS LAST, id DESC`. Балл считается по действующим ошибкам как сумма `severity × model_confidence`. Для добавленных человеком ошибок применяется вес уверенности 1. Отклонённые ошибки исключаются. У обработанного звонка без ошибок балл 0, у записи без результата — NULL.
6. **Ревью.** Ревизия 0 содержит исходную суммаризацию и письмо. При подтверждении правок заблокируйте строку `analysis`, проверьте ожидаемую ревизию, добавьте следующий номер и новые решения одной транзакцией. Для добавления ошибки создайте `finding` с источником `human`, диапазоны и решение `add` в этой транзакции. Передавайте генератору пару `(run_id, revision)`, читайте `call_qa.findings_at_revision(run_id, revision)` и записывайте письмо с той же парой. Представление `effective_finding` возвращает текущие решения. Суммаризация включает суть и основные ошибки, а `missed_opportunities` содержит массив объектов с пояснением `text` и, при наличии привязки, `first_word_no` и `last_word_no`. Результат перегенерации записывайте как новую версию, ручное редактирование письма также создаёт новую версию. Завершайте исходный запуск успешно после записи анализа, диапазонов и первой версии результатов.
7. **Чат и отправка.** Сообщение фиксирует ревизию, на которой собран контекст. Если в контекст вошло письмо, заполните `output_version_id`. Читайте сообщения по `created_at, id`. Действия чата идут через backend: перегенерация добавляет версию, перезапуск добавляет запуск. При нажатии кнопки отправки backend под блокировкой проверяет актуальность выбранной версии и ставит в очередь `letter_delivery` с обязательным `recipient`. Backend может взять адрес по умолчанию из `operator.email`, если он заполнен. Повтор на ту же версию ограничен уникальным `output_id`. При вызове почтового провайдера используйте ID доставки как ключ идемпотентности, если провайдер его поддерживает.
8. **Опциональное обучение на правках.** Если включено, сервис извлекает правило из решения и пишет `learned_rule`. Для RAG MVP используйте русский полнотекстовый поиск по `active_learned_rule`. Правила, переданные модели, фиксируйте в `analysis_learned_rule`. При подтверждённом конфликте фоновая задача проставляет в старом правиле `superseded_by` на более новое по паре `(created_at, id)`. Старое исчезает из выдачи сразу после коммита. Строка сохраняется для аудита. Детектор конфликтов и флаг включения принадлежат приложению.

## Контракт записи и восстановления V007

- **Слова.** Границы `[char_start, char_end)` отсчитываются от нуля в кодовых точках Unicode внутри `sentence.body`. ASR передаёт дословный токен с исходным регистром. PostgreSQL сверяет выделенную подстроку с `word.token`. В JS применяйте `Array.from(body).slice(start, end).join('')`. Для старых предложений миграция восстанавливает координаты по порядку токенов при полном совпадении текста с учётом пробелов и пунктуации. При расхождении сохраняет NULL для всего предложения до повторного выравнивания. Опубликованный текст предложения сохраняйте неизменным.
- **Ошибки.** Записывайте ошибку, её диапазоны и доказательства одной транзакцией. При фиксации у каждой ошибки должен остаться хотя бы один диапазон. Для фактической ошибки требуется однозначно подтверждённый факт. Миграция проверяет исторические ошибки и останавливается с их ID при отсутствии основания: недостающие диапазоны и ссылки следует восстановить по первоисточнику.
- **Тарифы.** `tariff_tool.lookup(snapshot_id, tariff_code, region, fact_key, day)` возвращает одну строку `(status, fact_id)`. Один подходящий факт с известной датой начала даёт `matched`; несколько кандидатов дают `ambiguous`; отсутствие кандидата, обязательного контекста или доказанной даты начала даёт `insufficient_data`. Регион и дату подставляет backend. Для текущего контракта календарная дата звонка вычисляется в зоне Europe/Moscow. При `matched` backend ещё сверяет смысл реплики, значение и единицы измерения, затем сохраняет ссылку на факт при расхождении. Непроверенное утверждение не публикуется как фактическая ошибка.
- **Ревью.** Ревизия 0 включает исходные ошибки модели. При нажатии «ОК» зафиксируйте новую ревизию и её решения одной транзакцией. Читайте ошибки из `findings_at_revision` только для существующей ревизии. При ручном добавлении вставляйте `finding` и `add` вместе. Сохраняйте исходные ошибки и решения добавлением строк.
- **Аренда.** В короткой транзакции вызовите `SELECT * FROM call_qa.claim_run(interval '60 seconds')`. Пустая выборка означает отсутствие свободных заданий. Результат содержит ID запуска, `attempt` и сохранённые ID транскрипта и эмоций. Сетевые и модельные вызовы выполняйте вне транзакции. До истечения аренды продлевайте её вызовом `checkpoint_run` с текущим этапом. После ASR вставьте транскрипт и слова, затем **в той же транзакции** вызовите `call_qa.checkpoint_run(run_id, attempt, ttl, 'emotions', 'running', transcript_id)`. После эмоций аналогично передайте оба ID и следующий этап `analysis`. Для завершения укажите статус `succeeded` или `failed`. Ошибка попытки должна откатывать всю транзакцию результатов. После истечения аренды следующий воркер получит новый номер попытки и продолжит по сохранённым ID. Используйте эти функции для всех обновлений запуска воркером. На время обновления с V006 остановите старые воркеры: прежние строки running без аренды доступны для немедленного подхвата.

## Ограничения и версионирование

| Поля | Контракт |
|---|---|
| `pipeline_run.status` | `queued`, `running`, `succeeded`, `failed`. `stage` может быть NULL или принимать `asr`, `emotions`, `analysis`, `drafting`. |
| `letter_delivery.status` | `queued`, `sending`, `sent`, `failed`. `sent_at` обязателен для `sent` и равен NULL для остальных статусов. |
| `finding.origin`, `finding.category` | `model` / `human` и `factual` / `logical` / `empathy` соответственно. |
| `finding_decision.decision`, `chat_message.role` | `accept` / `reject` / `add` и `user` / `assistant` соответственно. |
| `utterance.speaker`, `emotion_span.speaker` | `operator`, `customer`, `unknown`. У `emotion_span.label` открытый словарь модели, БД требует непустую метку. |
| Время, баллы и диапазоны | Для слов и эмоций `0 ≤ start_ms < end_ms`. Значения `severity`, `model_confidence`, `confidence` и `intensity` лежат в `[0, 1]`, если заполнены. `model_confidence` обязателен для `origin = 'model'` и равен NULL для `human`. Для ревизии действует `revision >= 0`, для пользовательского решения `revision > 0`, для диапазона ошибки `first_word_no <= last_word_no`. |

Закрытые словари реализованы через `text NOT NULL` и `CHECK`, а для необязательного `stage` допускается NULL. Это сохраняет действующий SQL-контракт, включая значение `accept` для подтверждения.

- `analysis(run_id, call_id)` ссылается на `pipeline_run(id, call_id)`, `analysis(transcript_id, call_id)` — на `transcript(id, call_id)`. `analysis(emotion_track_id, transcript_id)` ссылается на `emotion_track(id, transcript_id)`, что привязывает эмоции к тому же звонку через транскрипт.
- `learned_rule(source_run_id, source_revision, source_finding_id)` ссылается на `finding_decision(run_id, revision, finding_id)`. Источником правила может быть любое из трёх решений, включая отклонение. Свежесть определяется временем добавления; ID разрешает совпадения времени. Эта политика использует время записи строки, а не порядок коммитов.
- `tariff_fact.value` — JSON-скаляр: число (`499` с единицей в `unit`), строка (`"архивный"`) или булево значение (`true`). Ключ `(snapshot_id, tariff_code, fact_key, region, valid_from)` уникален, включая NULL в `valid_from`. Если старый снимок содержит дубликаты по этому ключу, V005 остановится. Перед повтором миграции нужно сверить дубли и их ссылки из `finding_evidence`.
- На один `pipeline_run` приходится до одного `analysis`. Повтор только LLM создаёт новый запуск с теми же `transcript_id` и `emotion_track_id`. ASR и эмоции можно переиспользовать.
- Поля границ в `review_output.missed_opportunities` хранятся в JSONB как MVP-компромисс. БД проверяет тип массива, а backend проверяет наличие обоих номеров, порядок границ и их принадлежность транскрипту текущего анализа.
- Длительность обработки вычисляется из `pipeline_run.started_at` и `finished_at`. У существующих `analysis` и `finding` время создания неизвестно и остаётся NULL. Новые строки получают `created_at` по умолчанию. Письма и решения версионируются добавлением строк.

## Границы ответственности

Backend проверяет полноту атомарного результата каждого этапа, таймкоды в пределах длительности аудио, допустимость переходов статусов и согласованность текста с токенами. Транскрипты, опубликованные снимки, решения и версии результатов записываются добавлением строк. Блокировка `analysis` сериализует запись ревизий и версий. Миграции создают контракт хранения. Вызовы ASR и LLM, crawler, почтовая интеграция, обработчики чата и API подключаются поверх него.

## Справочник отношений PostgreSQL

| Отношение                       | Тип               | Назначение                                                                                                                                           |
| ------------------------------- | ----------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------- |
| `call_qa.operator`              | Таблица           | Хранит карточку оператора: имя, внешний идентификатор и адрес для отправки письма. По оператору группируются записи на главном экране.               |
| `call_qa.call_recording`        | Таблица           | Регистрирует загрузку звонка и связывает её с оператором. Хранит URI MP3 в S3, имя файла, время звонка, регион, длительность и SHA-256 файла.                       |
| `call_qa.pipeline_run`          | Таблица           | Хранит одну попытку обработки звонка, её этап, статус и причину сбоя. Перезапуск создаёт новую строку и может ссылаться на родительский запуск.                                               |
| `call_qa.transcript`            | Таблица           | Хранит версию распознавания звонка и версию ASR. С этой записью связаны реплики, треки эмоций и результаты анализа.                                  |
| `call_qa.utterance`             | Таблица           | Задаёт порядок реплик в транскрипте и роль говорящего для каждой реплики.                                                                            |
| `call_qa.sentence`              | Таблица           | Хранит исходный текст предложения с пунктуацией и его порядковый номер внутри реплики.                                                               |
| `call_qa.word`                  | Таблица           | Хранит отдельное слово, его сквозной номер, принадлежность предложению и таймкоды. По этим данным интерфейс выделяет слова и перематывает аудио.     |
| `call_qa.emotion_track`         | Таблица           | Связывает результат модели эмоций с конкретным транскриптом и фиксирует версию модели.                                                               |
| `call_qa.emotion_span`          | Таблица           | Хранит роль говорящего, метку эмоции и границы интервала в аудио. Используется для окраски текста и закладок.                                        |
| `call_qa.knowledge_snapshot`    | Таблица           | Идентифицирует опубликованный снимок тарифных данных. Анализ закрепляет снимок, который использовался при проверке фактов.                           |
| `call_qa.tariff_fact`           | Таблица           | Хранит значение тарифного факта, регион, период действия, URL источника и время наблюдения. Tool читает эти данные для фактической проверки.         |
| `call_qa.analysis`              | Таблица           | Фиксирует входы и настройки одного анализа: запуск, транскрипт, трек эмоций, снимок каталога и версии LLM и промпта.                                 |
| `call_qa.finding`               | Таблица           | Хранит замечание модели или человека, его категорию, описание, предлагаемое исправление, серьёзность и уверенность модели.                           |
| `call_qa.finding_span`          | Таблица           | Привязывает замечание к одному из диапазонов слов анализируемого транскрипта. Первое и последнее слово задают границы выделения.                     |
| `call_qa.finding_evidence`      | Таблица           | Связывает фактическое замечание с тарифным фактом из снимка, закреплённого за этим анализом.                                                         |
| `call_qa.review_revision`       | Таблица           | Нумерует ревизии ревью в пределах анализа. Ревизия 0 соответствует исходному результату, следующие фиксируют наборы правок начальника.               |
| `call_qa.finding_decision`      | Таблица           | Хранит решение по замечанию в конкретной ревизии: подтвердить, отклонить или добавить.                                                               |
| `call_qa.review_output`         | Таблица           | Хранит версию суммаризации, списка упущенных возможностей и текста письма для конкретной ревизии. Ручная правка письма создаёт новую версию.         |
| `call_qa.letter_delivery`       | Таблица           | Ставит выбранную версию письма в очередь отправки и хранит получателя, подтверждение начальника, статус и результат доставки.                        |
| `call_qa.chat_message`          | Таблица           | Хранит сообщение пользователя или ассистента и ревизию ревью, по которой собран контекст чата.                                                       |
| `call_qa.learned_rule`          | Таблица           | Хранит правило, извлечённое из решения начальника, поисковое поле и ссылку на более новое правило, заменившее его при конфликте.                     |
| `call_qa.analysis_learned_rule` | Таблица           | Фиксирует, какие правила из правок начальника были переданы модели при конкретном анализе.                                                           |
| `call_qa.effective_finding`     | Представление     | Возвращает действующие замечания с последним решением по каждому. В выдачу входят замечания модели без отклонения и действующие добавления человека. |
| `call_qa.call_listing`          | Представление     | Возвращает запись звонка, статус последнего запуска, ID последнего успешного результата и взвешенный балл для сортировки.                            |
| `call_qa.active_learned_rule`   | Представление     | Возвращает действующие правила для поиска и передачи в LLM. Заменённые правила исключаются из выдачи.                                                |
| `call_qa.flyway_schema_history` | Служебная таблица | Flyway ведёт журнал применения миграций и сверяет сохранённые контрольные суммы при следующих запусках.                                              |
| `tariff_tool.tariff_fact` | Представление | Отдаёт тарифному tool факты и метаданные снимка через отдельную схему с правами только на чтение. |

## Дополнительный каталог SkyNet (V008)

Каждая строка принадлежит снимку knowledge_snapshot и содержит source_url и observed_at. Внешние ключи между таблицами включают snapshot_id. Пользователь skynet_tariff_reader читает одноимённые представления схемы tariff_tool.

| Таблица в call_qa | Назначение |
|---|---|
| catalog_offer | Тариф в регионе. |
| address_availability | Доступность тарифа для конкретного дома. |
| equipment | Модель оборудования. |
| equipment_offer | Цена и способ получения модели по тарифу. |
| tv_package | ТВ-пакет. |
| tariff_tv_package | Пакет и месячная доплата по тарифу. |
| tv_package_channel | Канал в составе пакета. |

```mermaid
erDiagram
    knowledge_snapshot ||--o{ catalog_offer : contains
    catalog_offer ||--o{ address_availability : contains
    knowledge_snapshot ||--o{ equipment : contains
    catalog_offer ||--o{ equipment_offer : contains
    equipment ||--o{ equipment_offer : contains
    knowledge_snapshot ||--o{ tv_package : contains
    catalog_offer ||--o{ tariff_tv_package : contains
    tv_package ||--o{ tariff_tv_package : contains
    tv_package ||--o{ tv_package_channel : contains
```

Используйте те же region и tariff_code, что и в tariff_fact. house_key идентифицирует дом с учётом корпуса и строения. Отсутствие строки означает неизвестную доступность. При адресном ограничении tool должен проверить дом до вывода о возможности подключения. Храните только публичные адресные условия.

Для оборудования purchase означает разовую цену, monthly_rental — месячную, included — включение без доплаты. Для ТВ ноль означает отсутствие доплаты, NULL — неизвестную цену. Время наблюдения само по себе не подтверждает применимость на дату звонка.

Сервис side_processes сравнивает тарифные факты и семь таблиц каталога и публикует изменения одной транзакцией. Он собирает квартирные тарифы Санкт-Петербурга, карточки оборудования и дополнительных ТВ-пакетов на страницах тарифов, а также списки каналов. Состав «Цифрового ТВ» привязан к конкретному тарифу. Стоимость пакета без явной цены остаётся NULL. Публичных результатов проверки отдельных домов в карточках нет: импортёр переносит существующие адресные записи с их исходным временем наблюдения. Для сохранения фактической ошибки по-прежнему нужен датированный факт через tariff_tool.lookup и finding_evidence.

## Рабочее место руководителя (V009)

В public.calls, transcript_segments, findings и chat_messages хранится рабочее состояние API с UUID из ветки транскрибатора. calls.model_report содержит JSON отчёта блока 3, transcript_segments.words — текст и времена слов ASR, audio_vote — акустическую оценку до объединения с текстом. Таблицы public.tariff_offers и coverage_entries сохранены для совместимости демо. В Compose источником тарифов служит tariff_tool.
