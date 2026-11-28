from __future__ import annotations

import logging
import os
import re
from collections.abc import Sequence

import httpx

from core.models import Call, Finding, TariffOffer, TranscriptSegment

logger = logging.getLogger(__name__)

QUESTION_WORDS = ("сколько", "какая цена", "после акции", "адрес", "когда", "можно ли", "есть ли")
AFFIRMATIVE = ("да", "верно", "правильно", "всё верно", "все верно", "именно так")
REPEAT_SIGNALS = ("я пока хотел", "я спрашивал", "а вопрос", "вы не ответили", "так сколько", "я хотел узнать")


def analyze_for_editor(call, session):
    """Keep an uploaded transcript available when a configured model is offline."""
    manual = call.processing_stage == "manual_transcript"
    try:
        with session.begin_nested():
            findings = analyze_call(call, session)
    except (httpx.HTTPError, ValueError) as error:
        logger.warning("Analysis failed for call %s (%s)", call.id, type(error).__name__)
        call.processing_status = "failed"
        call.processing_stage = "manual_transcript" if manual else "analysis"
        call.processing_error = "Анализ не завершён. Проверьте каталог и настройки моделей, затем повторите анализ."
        return []
    call.processing_status = "analysis_ready"
    call.processing_stage = "manual_transcript" if manual else "analyzed"
    call.processing_error = None
    return findings

def _contains_address(text: str) -> bool:
    return bool(re.search(r"\b(дом|улиц|проспект|переул|ленин|лесн|адрес)\b", text.casefold()))


def build_summary(segments: Sequence[TranscriptSegment]) -> str:
    lines = [f"{segment.speaker}: {segment.text.strip()}" for segment in segments if segment.text.strip()]
    if not lines:
        return "Для этого звонка пока нет расшифровки."
    excerpt = " ".join(lines[:5])
    if len(lines) > 5:
        excerpt += f" В разговоре всего {len(lines)} реплик; откройте транскрипт для полного контекста."
    return excerpt


def analyze_call(call: Call, session) -> list[Finding]:
    """Create conservative, evidence-linked draft findings from a transcript."""
    session.query(Finding).filter_by(call_id=call.id, status="proposed").delete()
    segments = sorted(call.segments, key=lambda segment: segment.start_ms)
    findings: list[Finding] = []

    for index, question in enumerate(segments):
        if question.speaker != "client" or "?" not in question.text:
            continue
        following = segments[index + 1 : index + 5]
        replies = [item for item in following if item.speaker == "operator"]
        if not replies:
            findings.append(Finding(
                call_id=call.id, category="logic", severity="high", confidence=0.62,
                title="Вопрос клиента мог остаться без ответа",
                explanation="В доступной расшифровке не найден ответ оператора. Проверьте соседние реплики и запись.",
                impact="Клиент мог завершить разговор без нужной информации.",
                suggestion="Коротко ответить на вопрос до перехода к оформлению или следующей теме.",
                # Keep what the client said and how the conversation continued,
                # so the supervisor can judge an unanswered-question suggestion in context.
                evidence_ids=[question.id, *[item.id for item in following[:3]]], question_status="unanswered",
            ))
            continue

        question_text = question.text.casefold()
        answer_text = " ".join(reply.text for reply in replies).casefold()
        continuation = [item for item in following if item.speaker == "client"]
        repeated = any(signal in item.text.casefold() for item in continuation for signal in REPEAT_SIGNALS)
        key_terms = [word for word in re.findall(r"[а-яa-z0-9]{4,}", question_text) if word not in {"после", "акции", "сколько", "будет", "можно", "ли"}]
        related = any(term in answer_text for term in key_terms) if key_terms else False
        if related and replies[-1].start_ms - question.start_ms > 12000:
            findings.append(Finding(
                call_id=call.id, category="timing", severity="low", confidence=0.55,
                title="Ответ прозвучал не сразу",
                explanation="Похоже, оператор вернулся к вопросу клиента позже. Проверьте оба фрагмента и решите, важно ли обсуждать задержку.",
                impact="Клиенту пришлось ждать ответа или повторно удерживать вопрос в разговоре.",
                suggestion="Отвечать на вопрос до перехода к оформлению; если нужно проверить данные, сказать об этом.",
                evidence_ids=[question.id, replies[-1].id], question_status="answered_later",
            ))
        elif repeated:
            context = [item.id for item in following[:4]]
            findings.append(Finding(
                call_id=call.id, category="logic", severity="medium", confidence=0.76,
                title="Клиент повторил вопрос после ответа оператора",
                explanation="Следующая реплика клиента похожа на просьбу вернуться к исходному вопросу. Проверьте оба фрагмента и решите, был ли ответ по существу.",
                impact="Клиенту пришлось ещё раз обозначить, какую информацию он хочет получить.",
                suggestion="Сначала коротко ответить на вопрос или объяснить, что нужно проверить, а затем переходить к оформлению.",
                evidence_ids=[question.id, *context], question_status="possibly_unanswered",
            ))

    # A question that confirms the address followed by an affirmative reply is not an omission.
    for index, segment in enumerate(segments[:-1]):
        next_segment = segments[index + 1]
        if segment.speaker == "operator" and "?" in segment.text and _contains_address(segment.text):
            if next_segment.speaker == "client" and any(word in next_segment.text.casefold() for word in AFFIRMATIVE):
                continue

    # Price claims are only evaluated when an address eligibility source exists.
    quoted_prices = {int(value) for value in re.findall(r"(?:^|\D)(\d{3,5})\s*(?:₽|руб)", " ".join(s.text for s in segments), re.I)}
    if quoted_prices and call.customer_address and not os.getenv("SKYNET_PRODUCT_DB"):
        offers = session.query(TariffOffer).filter_by(is_active=True).all()
        known_prices = {offer.price_from for offer in offers}
        if not any(price in known_prices for price in quoted_prices):
            findings.append(Finding(
                call_id=call.id, category="fact", severity="medium", confidence=0.35,
                title="Проверьте озвученную цену по адресу и условиям тарифа",
                explanation="В расшифровке есть цена, но доступность и срок действия предложения требуют проверки по справочнику.",
                impact="Клиенту важно понимать условия подключения и цену до согласия на тариф.",
                suggestion="Подтвердить адрес, доступность тарифа и срок действия цены; сообщить стоимость после акции, если она известна.",
                evidence_ids=[s.id for s in segments if re.search(r"\d{3,5}\s*(?:₽|руб)", s.text, re.I)],
                question_status="unknown",
            ))

    from core.product_analysis import run_models
    model_findings = run_models(call, session)
    if model_findings is None:
        call.model_report = None
    if model_findings is not None:
        findings = model_findings
    for finding in findings:
        session.add(finding)
    call.summary = build_summary(segments)
    unresolved = sum(1 for item in findings if item.severity == "high")
    call.priority_score = min(100, 35 * unresolved + sum(20 if item.category == "fact" else 10 for item in findings))
    call.priority_reasons = [item.title for item in findings]
    return findings


def final_feedback(findings: Sequence[Finding]) -> str:
    confirmed = [item for item in findings if item.status in {"accepted", "edited"}]
    if not confirmed:
        return "Руководитель не подтвердил замечания. Сохраните разговор как пример или добавьте комментарий для оператора."
    return "\n\n".join(f"{item.title}: {item.suggestion}" for item in confirmed)
