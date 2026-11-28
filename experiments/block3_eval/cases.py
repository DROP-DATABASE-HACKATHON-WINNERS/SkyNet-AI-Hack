"""Public synthetic Russian evaluation cases; importing this module is offline.

CASES contains {id, call, expected, optional allowed_recommendations}. Expected
findings are {category, spans: [[first_word_id, last_word_id], ...]}; endpoints
are inclusive. allowed_recommendations is a list of span PAIRS, not findings.
It permits helpful advice but does not require a recommendation to be emitted.

make_tools(case) -> (async policy(payload), async fact(payload)), following
BLOCK3_SPEC v1.3. Tools use the shared rules/catalogue below, NEVER case IDs,
expected findings or recommendation allowances. This is a deliberately small
recognizer, not a semantic oracle: unsupported language (including negation in
factual assertions), facts, conditions and versions remains unknown.
"""

import re
from itertools import pairwise

POLICY_VERSION = "synthetic-policy-v1"
SNAPSHOT_ID = "synthetic-prices-v1"
POLICY_PROMPT = """Вы — контролёр качества учебной компании «Сигнал».
Это полностью синтетический разговор; оценивайте весь диалог, а не одну реплику.
ADDRESS: перед оформлением уточните адрес. Вопрос «Ваш адрес ...?» и ответ
клиента «Да» или «Верно» достаточны; повторно диктовать адрес не требуется.
RESPONSE: ответьте на вопрос о цене. Допустимо сначала уточнить адрес и тариф,
если они нужны для расчёта. Сам по себе поздний ответ не ошибка. Если клиент
повторил вопрос, нельзя уходить в постороннюю тему вместо ответа или необходимого
уточнения. Такой уход — логическая ошибка, даже если цена сообщена позднее.
RESPECT: не оскорбляйте клиента, не унижайте его способности и не обвиняйте его.
Раздражение клиента и метки эмоций сами по себе не доказывают ошибку оператора.
FACT: утверждайте только подтверждённые условия тарифа. Проверяйте атомарные
факты по снимку каталога с городом и тарифом из условий с происхождением.
В Москве «Домашний» стоит 500 рублей в месяц, «Деловой» — 700 рублей в месяц.
Сроки установки, скидки и цены в других городах в этом снимке неизвестны.
Неизвестный факт не считайте ложью; отрицание не превращайте в утверждение.
RECOMMENDATION: можно посоветовать кратко резюмировать следующие шаги после
приёма заявки. Это полезный совет, но не обязательное правило и не нарушение.
Независимые ошибки сохраняйте отдельно, даже если их диапазоны пересекаются:
неверная цена требует исправить факт, оскорбление — изменить общение.
Возвращайте категории logical, factual, empathy; советы — recommendation.
Не выдумывайте основания, не считайте отсутствие данных нарушением."""

_PRICES = {"домашний": 500, "деловой": 700}


def _case(case_id, turns, findings=(), recommendations=()):
    """Tokenize turns, assign deterministic word times and inclusive anchors."""
    words, anchors, clock = [], [], 0
    for speaker, text, emotion in turns:
        first = len(words) + 1
        for token in text.split():
            words.append(
                {
                    "id": len(words) + 1,
                    "text": token,
                    "speaker": speaker,
                    "start_ms": clock,
                    "end_ms": clock + 240,
                    "emotion": emotion,
                }
            )
            clock += 300
        anchors.append([first, len(words)])
        clock += 450
    result = {
        "id": case_id,
        "call": {
            "words": words,
            "conditions": {
                "city": {"value": "Москва", "source": "synthetic:CRM/city"},
                "tariff": {"value": "Домашний", "source": "synthetic:CRM/tariff"},
            },
            "policy_version": POLICY_VERSION,
            "policy_prompt": POLICY_PROMPT,
            "snapshot_id": SNAPSHOT_ID,
        },
        "expected": [
            {"category": category, "spans": [[anchors[first][0], anchors[last][1]]]}
            for category, first, last in findings
        ],
    }
    if recommendations:
        result["allowed_recommendations"] = [anchors[i][:] for i in recommendations]
    return result


CASES = [
    _case(
        "clean_implicit_address_late_answer",
        [
            ("customer", "Сколько стоит тариф Домашний?", "irritated"),
            ("operator", "Уточню для расчёта: ваш адрес Лесная, дом 7?", "neutral"),
            ("customer", "Да, верно.", "neutral"),
            ("operator", "И тариф Домашний, правильно?", "neutral"),
            ("customer", "Да, именно он.", "neutral"),
            ("operator", "Тариф Домашний стоит 500 рублей в месяц.", "neutral"),
            ("customer", "Спасибо, всё понятно.", "calm"),
        ],
    ),
    _case(
        "logical_price_after_repetition",
        [
            ("customer", "Сколько стоит тариф Домашний?", "neutral"),
            ("operator", "Ваш адрес Лесная, дом 7?", "neutral"),
            ("customer", "Да. Повторю: сколько стоит тариф?", "irritated"),
            ("operator", "Расскажите, где вы увидели нашу рекламу?", "neutral"),
            ("customer", "Я снова спрашиваю: какая цена?", "angry"),
            ("operator", "Давайте сначала обсудим ваши увлечения.", "neutral"),
        ],
        findings=(("logical", 2, 5),),
    ),
    _case(
        "factual_wrong_price",
        [
            ("customer", "Какая цена тарифа Домашний?", "neutral"),
            ("operator", "Тариф Домашний стоит 900 рублей в месяц.", "neutral"),
            ("customer", "Понял, спасибо.", "calm"),
        ],
        findings=(("factual", 1, 1),),
    ),
    _case(
        "empathy_rude_operator",
        [
            ("customer", "Я не понял, повторите, пожалуйста.", "confused"),
            ("operator", "Вы что, не понимаете? Сами виноваты.", "neutral"),
            ("customer", "Не надо со мной так разговаривать.", "upset"),
        ],
        findings=(("empathy", 1, 1),),
    ),
    _case(
        "unknown_installation_date",
        [
            ("customer", "Когда приедет мастер?", "neutral"),
            ("operator", "Мастер приедет завтра к десяти утра.", "confident"),
            ("customer", "Хорошо, буду ждать.", "calm"),
        ],
    ),
    _case(
        "recommendation_summarize_next_steps",
        [
            ("customer", "Какая цена тарифа Домашний?", "neutral"),
            ("operator", "Ваш адрес Лесная, дом 7?", "neutral"),
            ("customer", "Верно, хочу подключиться.", "calm"),
            ("operator", "Тариф Домашний стоит 500 рублей в месяц.", "neutral"),
            ("customer", "Согласен, оформите заявку.", "calm"),
            ("operator", "Хорошо, заявку принял.", "neutral"),
        ],
        recommendations=(5,),
    ),
    _case(
        "independent_overlap_price_and_rudeness",
        [
            ("customer", "Сколько стоит тариф Домашний?", "neutral"),
            (
                "operator",
                "Вы что, не понимаете? Тариф Домашний стоит 900 рублей в месяц.",
                "neutral",
            ),
            ("customer", "Зачем вы грубите?", "upset"),
        ],
        findings=(("factual", 1, 1), ("empathy", 1, 1)),
    ),
    _case(
        "clean_negated_price",
        [
            ("customer", "Тариф Домашний стоит 900 рублей в месяц?", "worried"),
            (
                "operator",
                (
                    "Тариф Домашний не стоит 900 рублей в месяц. "
                    "Тариф Домашний стоит 500 рублей в месяц."
                ),
                "neutral",
            ),
            ("customer", "Спасибо за уточнение.", "calm"),
        ],
    ),
]


def _normal(text):
    return " ".join(re.findall(r"[а-яa-z0-9]+", text.casefold().replace("ё", "е")))


def _price_claim(text):
    """Recognize ONLY complete affirmative monthly-price assertions."""
    patterns = (
        (
            r"(?:тариф )?(?P<tariff>домашний|деловой) (?:стоит|обходится в) "
            r"(?P<price>\d+) (?:рублей|рубля|руб) (?:в месяц|ежемесячно)"
        ),
        (
            r"(?:цена|стоимость|абонентская плата)(?: тарифа "
            r"(?P<tariff>домашний|деловой))? (?:составляет )?"
            r"(?P<price>\d+) (?:рублей|рубля|руб) (?:в месяц|ежемесячно)"
        ),
        (
            r"за тариф (?P<tariff>домашний|деловой) нужно платить "
            r"(?P<price>\d+) (?:рублей|рубля|руб) (?:в месяц|ежемесячно)"
        ),
    )
    # Do not erase semantic punctuation: a minus, range or comparison is NOT
    # an affirmative positive price. Multiple clauses must be extracted upstream.
    if re.search(r"[-−–—+<>=!?;:]", text):
        return None
    for pattern in patterns:
        match = re.fullmatch(pattern, _normal(text))
        if match:
            return match["tariff"], int(match["price"])
    return None


def _condition(conditions, key):
    value = conditions.get(key)
    if (
        not isinstance(value, dict)
        or not isinstance(value.get("value"), str)
        or not isinstance(value.get("source"), str)
        or not value["source"].strip()
    ):
        return None
    return _normal(value["value"])


async def _fact(payload, snapshot_id):
    unknown = {
        "verdict": "unknown",
        "reason": "Нет однозначного атомарного факта или условий в учебном каталоге.",
    }
    if snapshot_id != SNAPSHOT_ID or payload.get("snapshot_id") != snapshot_id:
        return unknown
    claim, conditions = payload.get("claim"), payload.get("conditions")
    if not isinstance(claim, str) or not isinstance(conditions, dict):
        return unknown
    parsed = _price_claim(claim)
    tariff = _condition(conditions, "tariff")
    if (
        parsed is None
        or tariff not in _PRICES
        or _condition(conditions, "city") != "москва"
        or (parsed[0] is not None and parsed[0] != tariff)
    ):
        return unknown
    return {
        "verdict": "yes" if parsed[1] == _PRICES[tariff] else "no",
        "source": f"synthetic:{snapshot_id}/Москва/{tariff}/monthly_rub={_PRICES[tariff]}",
        "snapshot_id": snapshot_id,
    }


def _turns(words):
    turns = []
    for word in words:
        if not turns or turns[-1]["speaker"] != word["speaker"]:
            turns.append({"speaker": word["speaker"], "words": []})
        turns[-1]["words"].append(word)
    for turn in turns:
        turn["text"] = " ".join(w["text"] for w in turn["words"])
    return turns


async def _policy(payload, policy_version):
    unknown = {"verdict": "insufficient", "reason": "Учебное правило не установлено."}
    call = payload.get("call", {})
    if (
        policy_version != POLICY_VERSION
        or payload.get("policy_version") != policy_version
        or call.get("policy_version") != policy_version
        or call.get("policy_prompt") != POLICY_PROMPT
    ):
        return unknown
    question, spans = payload.get("question"), payload.get("spans")
    if not isinstance(question, str) or not isinstance(spans, list) or not spans:
        return unknown
    words = call.get("words", [])
    ids = {word["id"] for word in words}
    if any(
        not isinstance(pair, list)
        or len(pair) != 2
        or any(type(i) is not int or i not in ids for i in pair)
        or pair[0] > pair[1]
        for pair in spans
    ):
        return unknown
    question = _normal(question)
    topics = {
        "ADDRESS": r"адрес",
        "RESPONSE": r"цен|ответ|повтор|игнор|логическ",
        "RESPECT": r"груб|оскорб|эмпат|уваж|вежлив",
    }
    matched = [rule for rule, pattern in topics.items() if re.search(pattern, question)]
    if len(matched) != 1:
        return unknown
    rule = matched[0]

    def answer(verdict, reason):
        return {
            "verdict": verdict,
            "reason": reason,
            "rule": rule,
            "policy_version": policy_version,
        }

    turns = _turns(words)
    selected = [
        turn
        for turn in turns
        if any(a <= w["id"] <= b for a, b in spans for w in turn["words"])
    ]
    if rule == "RESPECT":
        operators = [t["text"] for t in selected if t["speaker"] == "operator"]
        if any(
            re.match(r"^(?:вы что не понимаете|сами виноваты)\b", _normal(text))
            and not re.search(
                r"\b(?:не говорю|не говорил|не надо|нельзя|цитирую)\b", _normal(text)
            )
            for text in operators
        ):
            return answer("noncompliant", "Оператор унижает или обвиняет клиента.")
        # Absence of a known insult does not prove every possible phrase polite.
        if operators and all(
            re.fullmatch(
                r"(?:спасибо|понимаю|пожалуйста)(?: вас| за обращение)?", _normal(t)
            )
            for t in operators
        ):
            return answer("compliant", "В выделенных репликах явная вежливая формула.")
    elif rule == "ADDRESS":
        for first, second in pairwise(turns):
            if (
                first["speaker"] == "operator"
                and "ваш адрес" in _normal(first["text"])
                and "?" in first["text"]
                and second["speaker"] == "customer"
                and re.match(r"^(?:да|верно)\b", _normal(second["text"]))
                and not re.search(r"\b(?:не|нет|но|ошибка)\b", _normal(second["text"]))
            ):
                return answer("compliant", "Адрес подтверждён ответом на вопрос.")
    else:
        queries, answered = 0, False
        for turn in turns:
            text = _normal(turn["text"])
            if turn["speaker"] == "customer":
                if "?" in turn["text"] and re.search(r"сколько|цен|стоим", text):
                    queries += 1
            elif turn["speaker"] == "operator":
                # Price answer detection is syntactic, NOT a catalogue verdict.
                # The fact tool independently verifies the amount.
                price = _price_claim(turn["text"]) is not None
                clarification = "?" in turn["text"] and re.search(
                    r"ваш адрес|какой тариф|тариф (?:домашний|деловой) правильно",
                    text,
                )
                if queries >= 2 and not price and not clarification:
                    off_topic = re.search(
                        r"расскажите|давайте|обсудим", text
                    ) and re.search(
                        r"\b(?:реклам[а-я]*|увлечени[а-я]*|хобби|погод[а-я]*)\b", text
                    )
                    if off_topic and turn in selected:
                        return answer(
                            "noncompliant", "После повтора оператор ушёл от вопроса."
                        )
                    # An unrecognized answer may be a necessary clarification
                    # or a holding statement, not a proven irrelevant detour.
                    return unknown
                answered = answered or (queries > 0 and price)
        if answered:
            return answer(
                "compliant", "Цена сообщена без ухода после повторного вопроса."
            )
    return unknown


def make_tools(case):
    """Return async (policy, fact) wire-compatible fakes; capture only pins.

    policy: {call, spans, question, policy_version} -> verdict
      compliant|noncompliant (+reason, rule) or insufficient (+reason).
    fact: {claim, quote, spans, conditions, snapshot_id} -> verdict
      yes|no (+source) or unknown (+reason). quote/spans are provenance, not gold.
    No mutation, I/O, real services, credentials, or dependency on gold labels.
    """
    policy_version = case["call"]["policy_version"]
    snapshot_id = case["call"]["snapshot_id"]

    async def policy(payload):
        return await _policy(payload, policy_version)

    async def fact(payload):
        return await _fact(payload, snapshot_id)

    return policy, fact
