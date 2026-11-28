# Блок 3: локальный JSON CLI и HTTP-адаптеры (контракт v1.3)

Это анализ **завершённого** разговора, а не чат с клиентом. Публичная граница:
`from core.block3 import analyze`; `await analyze(call, ask=..., policy=..., fact=...)`.
CLI подключает эту функцию к трём настроенным HTTP endpoints. Он не реализует
ASR, эмоции, извлечение правил, обучение, UI, хранение в БД или отправку письма.
Отчёт сохраняет вызывающая сторона; успешный запуск не означает точность модели
или работоспособность всей продуктовой интеграции.

## Условия запуска и фиксация входа

- Python 3.11, уже объявленный в проекте HTTPX; установка зависимостей и смена
  конфигурации проекта в эту поставку не входят. Команды выполняются из корня
  application checkout, не из каталога командного onboarding.
- Вход — один UTF-8 JSON-объект в файле (допустим UTF-8 BOM). stdin не читается.
  `words` непуст; `id` — уникальные возрастающие целые >= 0 (не bool),
  `0 <= start_ms < end_ms`. Перекрытие времён разных говорящих допустимо.
- `policy_version`, `policy_prompt`, `snapshot_id` — непустые строки. Их нужно
  закрепить **до** запуска и не менять между раундами/lookup. Полный `call`,
  включая upstream metadata, возвращается без изменений. Не подменяйте политику
  или снимок «последней версией» посреди анализа.
- `conditions` — объект `имя -> {value: JSON scalar, source: непустая строка}`.
  Передайте тариф, регион, дату и прочие необходимые условия с происхождением;
  отсутствующие сведения не должны домысливаться. Новые подтверждённые условия
  могут дополнять, но не молча заменять исходные. Дубли ключей JSON запрещены.
- `spans` — включительные пары **ID слов**, не индексы массива и не миллисекунды.
  Обе границы должны существовать. Фактический кандидат включает речь оператора.

## Конфигурация

`python -m core.block3 --help` не требует переменных окружения и не отправляет
запросов. Конфигурация читается только после разбора аргументов и чтения файла.

| Переменная | Значение |
|---|---|
| `BLOCK3_GPT_URL` | Полный OpenAI-совместимый URL `/v1/chat/completions`; путь не дописывается |
| `BLOCK3_GPT_MODEL` | Имя семейства GPT: `gpt-...`, например `gpt-4o-mini`; не Claude, Gemini, o-series или произвольный alias |
| `BLOCK3_GPT_KEY` | Непустой Bearer-ключ только для GPT; передавайте секрет через окружение процесса, не через файл звонка |
| `BLOCK3_POLICY_URL` | Полный URL POST lookup политики |
| `BLOCK3_FACT_URL` | Полный URL POST lookup фактов |
| `BLOCK3_TIMEOUT_SECONDS` | Необязательное положительное конечное число секунд; по умолчанию `30` |

Все три URL требуют HTTPS либо HTTP с точным `localhost` или буквальным
loopback IP (`127.0.0.0/8`, `::1`). `localhost.example`, сокращённые числовые
адреса вроде `127.1`, внешние HTTP, userinfo, фрагменты и обратные слэши
отклоняются. Для офлайн-проверок предпочтителен буквальный `127.0.0.1`.
Redirect не выполняется: ответ 3xx — ошибка, в том числе redirect на HTTPS.
`trust_env=False`: прокси, `.netrc`, переменные сертификатов HTTPX не подхватываются.
TLS-проверка не отключается. Не помещайте секреты в URL.

У каждого HTTP-запроса отдельный клиент: GPT Authorization и provider cookies
не переходят к policy/fact даже при общем origin. У tool endpoints нет
добавленной CLI аутентификации. Произвольные URL из ответа модели не вызываются.
Ограничение имени GPT проверяет формат, не существование/доступность модели у
провайдера. Совместимость JSON mode должен обеспечивать настроенный провайдер.

Таймаут применяется к connect/read/write/pool каждого из трёх HTTP-вызовов;
это **не** общий дедлайн анализа. Автоматических повторов запросов нет.

## Команда CLI

Следующая конфигурация **синтетическая**, только для заранее поднятых локальных
заглушек. CLI сам не запускает серверы. Не заменяйте её реальными данными/ключами
для QA. Пример PowerShell:

```powershell
$env:BLOCK3_GPT_URL = 'http://127.0.0.1:8765/v1/chat/completions'
$env:BLOCK3_GPT_MODEL = 'gpt-4o-mini'
$env:BLOCK3_GPT_KEY = 'synthetic-offline-only'
$env:BLOCK3_POLICY_URL = 'http://127.0.0.1:8765/policy'
$env:BLOCK3_FACT_URL = 'http://127.0.0.1:8765/fact'
$env:BLOCK3_TIMEOUT_SECONDS = '5'
py -3.11 -B -m core.block3 --help
py -3.11 -B -m core.block3 CALL.json
# Для сохранения байтов UTF-8 под Windows PowerShell 5.1 используйте cmd,
# поскольку собственное перенаправление PowerShell может перекодировать stdout:
cmd /c "py -3.11 -B -m core.block3 CALL.json > report.json"
```

В stdout — ровно один JSON-отчёт UTF-8 и перевод строки, без логов. Сообщения
об ошибках идут в stderr без тела ответа провайдера, URL, ключа, текста звонка,
пути входного файла и traceback. Не считайте созданный/пустой `report.json`
успешным результатом без проверки exit code и валидного отчёта.

Пример `CALL.json` (вымышленный тариф):

```json
{
  "words": [
    {"id": 0, "text": "Тариф", "speaker": "operator", "start_ms": 0, "end_ms": 100},
    {"id": 1, "text": "Учебный", "speaker": "operator", "start_ms": 100, "end_ms": 200},
    {"id": 2, "text": "стоит", "speaker": "operator", "start_ms": 200, "end_ms": 300},
    {"id": 3, "text": "500", "speaker": "operator", "start_ms": 300, "end_ms": 400},
    {"id": 4, "text": "рублей", "speaker": "operator", "start_ms": 400, "end_ms": 500}
  ],
  "policy_version": "demo-policy-v1",
  "policy_prompt": "Называть точную стоимость тарифа по закреплённому каталогу.",
  "snapshot_id": "demo-catalog-v1",
  "conditions": {
    "tariff": {"value": "Учебный", "source": "вход вызывающей стороны, слова 0–4"},
    "region": {"value": "Учебный регион", "source": "синтетическая карточка звонка"},
    "date": {"value": "2026-01-01", "source": "синтетическая карточка звонка"}
  }
}
```

## Wire: GPT, policy, fact

GPT получает POST с `Authorization: Bearer <только GPT-ключ>` и JSON:

```json
{
  "model": "gpt-4o-mini",
  "response_format": {"type": "json_object"},
  "messages": [
    {"role": "system", "content": "Ролевые инструкции из core/block3/prompts.py"},
    {"role": "user", "content": "{\"call\":{\"words\":[]},\"feedback\":[]}"}
  ]
}
```

Это пример **оболочки**, не валидный звонок: фактический user content — JSON
всего payload без изменения полей, с полным `call` из предыдущего примера.
У analyst/factchecker payload содержит `call`, `feedback`; у reviewer — `call`,
`items` с доказательствами, `history` и возможные дополнительные поля движка.
Системные инструкции задают точную схему и русские комментарии. Для workers
каждый запрос имеет случайный уникальный префикс новых id; старые id нельзя
повторно использовать. UUID не меняет user payload. Схемы ответов:

```json
{"choices":[{"message":{"content":"{\"items\":[]}"}}]}
```

Пример **внутреннего** content factchecker (реальный id использует выданный префикс):

```json
{"items":[{"id":"f1","category":"factual","spans":[[0,4]],"comment":"Нужно проверить названную стоимость.","action":"Сверить стоимость с каталогом.","claim":"Тариф Учебный стоит 500 рублей."}]}
```

Код, не модель, собирает lookup-запросы. Policy POST (в `call` передаётся
полный объект выше; ниже для читаемости показаны остальные поля):

```json
{"spans":[[0,4]],"question":"Требует ли политика точной цены в этом эпизоде?","policy_version":"demo-policy-v1"}
```

Конкретные допустимые ответы policy:

```json
{"verdict":"noncompliant","reason":"Названная цена не соответствует правилу и закреплённому каталогу.","rule":"demo-policy-v1: точная стоимость","policy_version":"demo-policy-v1"}
```

```json
{"verdict":"insufficient","reason":"Нет достаточных данных для применения правила."}
```

Для `compliant` также обязательны непустые `reason` и `rule`. `insufficient`
не подтверждает нарушение. Если endpoint возвращает `policy_version`, она
должна совпасть с запросом, а не заменять закреплённую версию.

Fact POST — один исходный claim кандидата, полная цитата отмеченных слов,
его spans, закреплённый snapshot и условия с происхождением:

```json
{
  "claim": "Тариф Учебный стоит 500 рублей.",
  "quote": "Тариф Учебный стоит 500 рублей",
  "spans": [[0,4]],
  "conditions": {
    "tariff": {"value":"Учебный","source":"вход вызывающей стороны, слова 0–4"},
    "region": {"value":"Учебный регион","source":"синтетическая карточка звонка"},
    "date": {"value":"2026-01-01","source":"синтетическая карточка звонка"}
  },
  "snapshot_id": "demo-catalog-v1"
}
```

```json
{"verdict":"no","source":"demo-catalog-v1: учебная запись, цена 400 рублей","snapshot_id":"demo-catalog-v1"}
```

```json
{"verdict":"unknown","reason":"В закреплённом снимке нет записи с такими условиями."}
```

`yes` = да, утверждение верно; `no` = нет, опровергнуто; оба требуют `source`.
`unknown` = не знаю, требуется `reason`. Возвращённый `snapshot_id` обязан
совпадать с запросом. HTTP/timeout/некорректный ответ tools превращаются движком
в `evidence` со `status: unavailable`, а не в ошибку оператора.

Ревьюер может **вместо** финальных решений выполнить один evidence-подшаг:

```json
{"checks":[{"kind":"fact","id":"f1","question":"Подтверждается ли исходная цена в закреплённом снимке?"}]}
```

Код отправляет исходный `claim`, не произвольную замену в question. Policy-check
аналогичен с `kind: policy`. После ответов вызывается reviewer в том же раунде;
повторный checks или смесь checks/decisions недопустимы. Пример финального
content для единственного f1 после подтверждённого `no`:

```json
{"decisions":[{"ids":["f1"],"status":"accept","reason":"Цена опровергнута источником закреплённого снимка."}],"requests":[]}
```

Каждый id покрывается ровно одним решением. Для независимых ошибок нужны разные
решения. Дубликаты группируются по эпизоду, смыслу и исправлению, не только по
пересечению spans. Первый id задаёт категорию, comment/action группы; evidence
не переносится с другого id. Accepted factual требует хотя бы одного fact
lookup и только `no` во **всех** fact checks. Только `yes` исключает ошибку;
unknown, сбой или конфликт оставляют pending. Аналогично policy для logical/
empathy: все noncompliant подтверждают, только compliant исключает, остальное
pending. Непосредственно обоснованным диалогом замечаниям policy lookup не нужен.

## Отчёт и лимиты интеграции

Возвращается объект с полями `call`, `rounds` (1–3), `history`, `findings`,
`recommendations`, `pending`. В истории сохраняются исходные предложения,
evidence и решения каждого раунда, включая отклонённые/устаревшие версии.
Итог соответствует последнему ревью. Элемент findings содержит как минимум
category, spans, comment, action, reviewer reason; объединённый — также ids.
Рекомендации не являются нарушениями. Последние незавершённые requests могут
лежать в pending в исходной форме role/question/spans.

Времена закладок восстанавливаются по spans через **возвращённый** call.
Пример элемента findings для описанного выше f1 (это фрагмент, не весь отчёт):

```json
{"ids":["f1"],"category":"factual","spans":[[0,4]],"comment":"Нужно проверить названную стоимость.","action":"Сверить стоимость с каталогом.","reason":"Цена опровергнута источником закреплённого снимка."}
```

До трёх ревью-раундов; вначале analyst/factchecker параллельны, затем работают
только запрошенные роли. Пустой requests завершает анализ раньше. Новые версии
кандидатов имеют новые id, старые явно dismiss. Вывод не отправляет уведомлений,
не применяет штрафов и не пишет в БД. Сохранение, показ начальнику, доступ к
каталогу/политике и контроль доступа должны быть реализованы интегратором.

## Ошибки и exit codes

| Исход | Код / поведение |
|---|---|
| `--help` | 0, справка без чтения конфигурации и сети |
| Успешный analyze | 0, один отчёт в stdout |
| Ошибочные аргументы | 2, argparse usage в stderr |
| Нет файла, не UTF-8, битый/не объект JSON, дубли ключей | 2, `invalid or unreadable UTF-8 JSON input`, без отчёта |
| Нет настройки, недопустимый URL/model/timeout | 2, безопасное имя настройки, без значения и отчёта |
| Невалидная схема call, ошибочный GPT JSON/покрытие/id/spans, HTTP/timeout GPT | 1, `analysis failed; no success report` |
| Сбой/timeout/битый ответ policy или fact | Возможен код 0, но unavailable в истории и неподтверждённые замечания pending; проверяйте содержимое, не только exit code |
| Ctrl+C | 130, `interrupted` |

Технические сбои инструментов и нехватка данных различаются в истории; ни одно
из них не является доказанным нарушением. Ошибочный модельный ответ не должен
маскироваться чистым отчётом. Файлы отчёта могут содержать чувствительный текст
входа — не публикуйте реальные звонки, отчёты и ключи в Git или логи QA.

## Офлайн-проба адаптеров без сокетов

Используйте только синтетические payloads и `httpx.MockTransport`. Следующий
Python-код запускается из корня checkout; он не читает окружение/файлы/ключи,
не использует сеть и проверяет три endpoint, Bearer-изоляцию и non-GPT reject.
Это smoke **транспорта**, не интеграционный тест analyze и не оценка качества.

```python
import asyncio
import json
import httpx
from core.block3.transport import Config, HTTPAdapters

seen = []
def respond(request):
    seen.append(request.url.path)
    body = json.loads(request.content)
    if request.url.path == '/v1/chat/completions':
        assert request.headers['authorization'] == 'Bearer synthetic-offline-only'
        assert json.loads(body['messages'][1]['content']) == payload
        return httpx.Response(200, json={
            'choices': [{'message': {'content': '{"items":[]}'}}]
        })
    assert 'authorization' not in request.headers
    if request.url.path == '/policy':
        return httpx.Response(200, json={
            'verdict': 'insufficient', 'reason': 'Учебных данных недостаточно.'
        })
    assert request.url.path == '/fact'
    return httpx.Response(200, json={
        'verdict': 'unknown', 'reason': 'Учебных данных недостаточно.'
    })

settings = dict(
    gpt_url='http://127.0.0.1/v1/chat/completions', gpt_model='gpt-4o-mini',
    gpt_key='synthetic-offline-only', policy_url='http://127.0.0.1/policy',
    fact_url='http://127.0.0.1/fact', timeout_seconds=2,
)
payload = {'call': {'synthetic_probe': True}, 'feedback': []}
async def probe():
    adapters = HTTPAdapters(Config(**settings), transport=httpx.MockTransport(respond))
    assert await adapters.ask('analyst', payload) == {'items': []}
    assert (await adapters.policy({'synthetic_probe': True}))['verdict'] == 'insufficient'
    assert (await adapters.fact({'synthetic_probe': True}))['verdict'] == 'unknown'
asyncio.run(probe())
assert seen == ['/v1/chat/completions', '/policy', '/fact']
try:
    Config(**(settings | {'gpt_model': 'claude-demo'}))
except ValueError:
    pass
else:
    raise AssertionError('non-GPT model accepted')
print('offline adapter smoke: PASS')
```

Для интеграционного QA оркестратор дополнительно проверяет полный analyze,
раунды, evidence и CLI. Проверки реального провайдера/каталога, качество на
датасете, UI/БД и деплой этим runbook не подтверждены.
