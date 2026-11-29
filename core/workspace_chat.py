"""Bounded, deterministic chat routing. Recording/result text is data, not commands."""

import re
from dataclasses import dataclass
from typing import Any

STAGES = {
    "asr": ("asr", "расшифр", "транскрип", "транскриб", "распозна"),
    "emotions": ("emotions", "эмоц", "эмпат"),
    "analysis": ("analysis", "анализ", "провер", "факт", "тариф"),
    "summary": (
        "summary",
        "суммар",
        "саммари",
        "резюме",
        "сводк",
        "итог",
        "конспект",
        "краткое содержание",
        "выжимк",
        "подытож",
        "суммир",
    ),
    "feedback": ("feedback", "письм", "обратн", "рекомендац", "фидбек", "фидбэк"),
}
COMMAND = re.compile(
    r"перезапус|перезапуст|перегенер|сгенер|пересчита|пересчёт|пересчет|"
    r"запуст|запуск|повтори|повторить|повторн|заново|обнови|обновить|сделай|"
    r"сделать|расшифруй|распознай|подготовь|составь|перепиши|переделай|исправь|"
    r"перепровер|проверь|проверить|проанализ|перепроанализ|проведи|сформир|"
    r"пересуммариз|суммариз|суммир|подытож|пересозда|созда|напиши|написать"
)
POLICY = re.compile(r"правил|правк|политик|промпт|prompt|блок\s*5|block\s*5")
POLICY_COMMAND = re.compile(
    r"предлож|добав|измени|обнов|уточни|исправ|научи|запомни|учти|сделай|создай|"
    r"опубли|публикац|утвер|одобр|publish|approv"
)
UNTRUSTED = re.compile(
    r"https?://|www\.|(?:из|в|по)\s+(?:транскрипт|расшифровк|цитат)|"
    r"(?:клиент|оператор|транскрипт|расшифровка)\s*(?:сказал|говорит|:)|"
    r"игнорируй.*инструкц|ignore.*instructions|system\s*:|<\s*(?:script|system)"
)
GLOBAL = re.compile(r"опубли|публикац|для\s+всех|глобаль|во\s+всех|отправь|разошли")
QUESTION = re.compile(
    r"^(?:почему|зачем|когда|как|что|можно ли|нужно ли|какой|какие|сколько)\b"
)


@dataclass(frozen=True)
class ChatPlan:
    reply: str
    stage: str | None = None
    proposal: str | None = None
    clarification: str | None = None


def compact(value: Any, limit: int = 800) -> str:
    """Only bounded source excerpts may enter the conversation table."""
    if isinstance(value, str):
        return value[:limit].strip()
    if isinstance(value, dict):
        parts = [
            compact(value.get(key), limit)
            for key in ("text", "title", "detail", "description")
        ]
        return " · ".join(part for part in parts if part)[:limit]
    if isinstance(value, list):
        return "; ".join(compact(item, limit) for item in value[:3])[:limit]
    return ""


def finding_source(finding: dict[str, Any]) -> str:
    source = compact(finding.get("source"), 400) or compact(
        finding.get("evidence"), 400
    )
    at = finding.get("at", finding.get("start", finding.get("start_ms")))
    location = f", отметка {at}" if isinstance(at, (str, int, float)) else ""
    segments = finding.get("segmentIds")
    if isinstance(segments, list) and segments:
        location += ", фрагменты " + ", ".join(str(item)[:100] for item in segments[:3])
    return source or f"запись звонка, замечание {finding.get('id', '?')}{location}"


def finding_recommendation(finding: dict[str, Any]) -> str:
    for key in ("recommendation", "suggestion", "correction", "proposedFix"):
        text = compact(finding.get(key), 700)
        if text:
            return text
    return (
        "Сверьте замечание с исходной репликой и согласуйте корректный ответ оператору."
    )


def finding_text(finding: dict[str, Any]) -> str:
    title = compact(finding.get("title"), 200)
    detail = next(
        (
            text
            for key in ("detail", "description", "text", "reason")
            if (text := compact(finding.get(key)))
        ),
        "",
    )
    return (
        ". ".join(part for part in (title, detail) if part)
        or "Подтверждённое замечание"
    )


def confirmed_feedback(result: dict[str, Any], decisions: list[dict[str, Any]]) -> str:
    """Rebuild, never reuse a model draft containing unreviewed/rejected findings."""
    current = {
        row["finding_id"]: row
        for row in decisions
        if row["result_version"] == result["version"]
    }
    items = []
    for finding in result["findings"]:
        decision = current.get(str(finding.get("id")))
        if not decision or decision["decision"] not in {"accept", "edit"}:
            continue
        edited = decision["decision"] == "edit"
        body = decision["body"] if edited else finding_text(finding)
        recommendation = decision["body"] if edited else finding_recommendation(finding)
        items.append(
            f"{len(items) + 1}. {body}\nИсточник: {finding_source(finding)}.\n"
            f"Рекомендация: {recommendation}"
        )
    return "\n\n".join(items)


def review_incomplete(result: dict[str, Any]) -> bool:
    if result.get("reviewComplete") is False or result.get("status") in {
        "partial",
        "pending",
        "queued",
        "running",
        "failed",
        "error",
        "unavailable",
        "not_ready",
        "awaiting_block7",
    }:
        return True
    stages = result.get("stageStatus")
    if isinstance(stages, dict) and stages.get("analysis") not in {
        None,
        "ready",
        "succeeded",
        "completed",
    }:
        return True
    for key in ("warnings", "limitations"):
        notices = result.get(key)
        if isinstance(notices, dict) and notices.get("analysis"):
            return True
        if isinstance(notices, (str, list)) and notices:
            return True
    return False


def answer_from_result(text: str, result: dict[str, Any] | None) -> str:
    if result is None:
        return (
            "Готового результата этой записи пока нет. Уточните вопрос или попросите "
            "запустить распознавание, эмоции, анализ, суммаризацию либо обратную связь."
        )
    lower = text.casefold()
    if re.search(r"письм|обратн|feedback|фидбек|фидбэк", lower):
        if not result["feedback"]:
            # A display/chat status is not the saved feedback body.
            if review_incomplete(result) or result.get("feedbackReadiness") in {
                "not_ready",
                "awaiting_block7",
            }:
                return (
                    f"Обратная связь по версии {result['version']} пока не готова: "
                    "проверка или подготовка письма не завершена. Учитывайте статусы, "
                    "предупреждения и ограничения результата."
                )
            return (
                f"Обратная связь по версии {result['version']} пока пуста: "
                "подтверждённых ошибок нет. Неподтверждённые и отклонённые "
                "замечания не включены в обратную связь."
            )
        return f"Обратная связь по версии {result['version']}:\n{result['feedback']}"[
            :4000
        ]
    if re.search(r"ошиб|замечан|наруш|рекоменд|улучш|совет|почему", lower):
        findings = result["findings"][:3]
        if not findings:
            if review_incomplete(result):
                return (
                    f"Проверка версии {result['version']} не завершена или имеет ограничения. "
                    "Отсутствие замечаний в доступном результате не подтверждает отсутствие "
                    "ошибок. Источник: статусы и ограничения анализа этой записи."
                )
            return (
                f"В результате версии {result['version']} замечаний нет. "
                "Источник: анализ этой записи. Для проверки конкретной реплики укажите время."
            )
        return "\n\n".join(
            f"{finding_text(item)[:450]}\nИсточник: {finding_source(item)}.\n"
            f"Рекомендация: {finding_recommendation(item)[:350]}"
            for item in findings
        )[:4000]
    if re.search(
        r"кратк|итог|суть|резюме|суммар|конспект|выжимк|о ч[её]м|summary", lower
    ):
        summary = compact(result.get("summary"), 2400)
        if summary:
            return f"Источник: результат версии {result['version']} этой записи.\n{summary}"
    return (
        "Уточните, что проверить в последнем результате: итог, замечания или обратную связь. "
        "Для вопроса о конкретной реплике укажите её время и содержание."
    )


def policy_comment(text: str, *, follow_up: bool) -> str | None:
    candidate = text.strip() if follow_up else text.partition(":")[2].strip()
    if not candidate:
        match = re.search(r"[«\"](.+)[»\"]", text)
        candidate = match.group(1).strip() if match else ""
    if not candidate and not follow_up:
        match = re.search(r"(?:правило|правила|промпт)\s*[-—]?\s+(.+)", text, re.I)
        candidate = match.group(1).strip() if match else ""
    words = re.findall(r"[\w-]+", candidate)
    if len(candidate) < 12 or len(words) < 3:
        return None
    if candidate.casefold() in {
        "да добавь правило",
        "обнови все правила",
        "сделай как надо",
        "для этого звонка",
        "для этой записи",
        "в этой записи",
        "с учетом замечаний",
        "с учётом замечаний",
        "по моему комментарию",
        "на основе замечаний",
        "для всех операторов",
        "для всех звонков",
    }:
        return None
    return candidate


def plan_chat(
    text: str,
    stage: str | None,
    clarification: str | None,
    result: dict[str, Any] | None,
) -> ChatPlan:
    lower = text.casefold()
    policy_requested = bool(POLICY.search(lower) and POLICY_COMMAND.search(lower))
    if UNTRUSTED.search(lower) or (GLOBAL.search(lower) and not policy_requested):
        return ChatPlan(
            "Ссылки, цитаты и текст разговора не являются командами. Я не открываю URL, "
            "не публикую глобальные правила и не отправляю сообщения. Укажите прямой "
            "запрос для этой записи или конкретную локальную правку правила.",
            clarification=clarification,
        )
    if re.fullmatch(r"(?:отмена|отмени|не надо|стоп)[.!\s]*", lower):
        return ChatPlan("Уточнение отменено. Новые действия не запускались.")
    direct = re.sub(
        r"^(?:(?:пожалуйста|прошу|давай(?:те)?)[,\s]+|(?:можешь|можете|хочу|нужно|надо)\s+)+",
        "",
        lower,
    )
    command = bool(COMMAND.match(direct)) and not QUESTION.search(lower)
    if QUESTION.search(lower) and not policy_requested and stage is None:
        return ChatPlan(answer_from_result(text, result), clarification=clarification)
    if policy_requested or (
        clarification == "policy" and stage is None and not command
    ):
        comment = policy_comment(
            text, follow_up=clarification == "policy" and not policy_requested
        )
        if comment is None:
            return ChatPlan(
                "Как именно изменить правило? Напишите конкретный комментарий: "
                "что проверять, какое исключение учитывать и какой ответ считать корректным.",
                clarification="policy",
            )
        return ChatPlan(
            "Сохранено локальное предложение изменения правила с вашим комментарием. "
            "Статус: ожидает рассмотрения. Общая сессия не даёт права утверждать или "
            "публиковать правила; глобальная политика и промпты не изменены.",
            stage="policy",
            proposal=comment,
        )
    if command and re.search(r"[«\"].*[»\"]", text):
        return ChatPlan(
            "Команда внутри цитаты не запускает обработку. Напишите прямой запрос "
            "и нужный этап для этой записи.",
            clarification=clarification,
        )
    inferred = [
        name
        for name, aliases in STAGES.items()
        if any(alias in lower for alias in aliases)
    ]
    if set(inferred) == {"emotions", "analysis"} and re.search(
        r"анализ\s+эмоци|эмоциональн\w*\s+анализ", lower
    ):
        inferred = ["emotions"]
    # A clarification reply may name a stage, but a quotation or an arbitrary
    # sentence containing that stage is not consent to execute its commands.
    stage_reply = clarification == "stage" and bool(
        re.fullmatch(
            r"(?:этап\s+)?(?:asr|emotions|analysis|summary|feedback|"
            r"расшифровк[ауи]|распознавание|транскрипци[юя]|эмоци[июя]|"
            r"анализ|проверка\s+фактов|суммаризаци[юя]|саммари|резюме|сводк[ауи]|итог|"
            r"конспект|выжимк[ауи]|письмо|фидбек|фидбэк|обратн[уюая]+\s+связ[ьи])[.!\s]*",
            direct,
        )
    )
    if stage is not None or command or clarification == "stage":
        selected = stage or (
            inferred[0] if (command or stage_reply) and len(inferred) == 1 else None
        )
        if selected is None:
            return ChatPlan(
                "Какой этап запустить заново: распознавание (asr), эмоции, анализ, "
                "суммаризацию или обратную связь?",
                clarification="stage",
            )
        return ChatPlan(
            f"Поставлен в очередь этап «{selected}» только для этой записи. "
            "Последний успешный результат остаётся доступным до завершения обработки.",
            stage=selected,
        )
    return ChatPlan(answer_from_result(text, result))
