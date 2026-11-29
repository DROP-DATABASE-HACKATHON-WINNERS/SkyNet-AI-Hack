"""Create a local redacted copy of caller text for cloud models."""

import json
import re
from bisect import bisect_left, bisect_right
from difflib import SequenceMatcher
from functools import lru_cache
from typing import Any

from natasha import Doc, NewsEmbedding, NewsNERTagger, Segmenter

EMAIL = re.compile(r"[\w.!#$%&'*+/=?^`{|}~-]+@[\w-]+(?:\.[\w-]+)+", re.IGNORECASE)
PHONE = re.compile(
    r"(?<![\w\d])(?:\+?7|8)(?:[ ().\-–]*\d){8,10}(?![\d-])"
    r"|(?<![\w\d])\(?9\d{2}\)?(?:[ .\-–]*\d){7}(?!\d)",
    re.IGNORECASE,
)
LABELLED_PHONE = re.compile(r"(\b(?:номер телефона|телефон|мобильный|позвоните по номеру)\s*[:–-]?\s*)\+?\d(?:[ ().\-–]*\d){6,14}(?!\d)", re.IGNORECASE)
LABELLED_ID = re.compile(r"(\b(?:паспорт|снилс|инн|номер договора|лицевой сч[её]т)\s*[:№–-]?\s*)\d(?:[ \-–]*\d){4,19}(?!\d)", re.IGNORECASE)
_STREET = r"(?:ул(?:ица|ице|ицы)?\.?|проспект[аеу]?|пр[.-]?т\.?|переул(?:ок|ке|ка)|пер\.|шоссе|набережн(?:ая|ой)|бульвар|проезд|площадь)"
_HOUSE = r"\d{1,4}(?:[/\-]\d{1,4})?(?:[а-я](?![а-я]))?"
_UNIT = r"(?:д(?:ом(?:а|е)?)?|корп(?:ус)?|стр(?:оение)?|кв(?:артира|артире)?|подъезд|офис)\.?"
_TAIL = rf"\s*,?\s*(?:д(?:ом)?\.?\s*)?{_HOUSE}(?!\w)(?:\s*,?\s*{_UNIT}\s*{_HOUSE}(?!\w))*"
ADDRESS = re.compile(
    rf"\b{_STREET}\s+(?:[а-яёa-z][а-яёa-z\-]*|\d+[а-яё]*[-‑][а-яё]+)(?:[ \t]+[а-яёa-z][а-яёa-z\-]*){{0,5}}?{_TAIL}"
    rf"|\b[а-яёa-z][а-яёa-z\-]*\s+{_STREET}{_TAIL}"
    rf"|\b{_UNIT}\s*{_HOUSE}(?!\w)(?:\s*,?\s*{_UNIT}\s*{_HOUSE}(?!\w))*",
    re.IGNORECASE,
)
LABELLED_ADDRESS = re.compile(rf"(\bадрес\s*[:–-]\s*)(?:[а-яёa-z][а-яёa-z\-]*\s+){{1,6}}?{_HOUSE}(?!\w)", re.IGNORECASE)
LOWERCASE_NAME = re.compile(r"(\b(?i:меня зовут|мо[её] имя|фио|на имя)\s*[:–-]?\s*)([а-яё-]+(?: +[а-яё-]+){0,2})")


@lru_cache(maxsize=1)
def _name_model():
    return Segmenter(), NewsNERTagger(NewsEmbedding())


def mask_text(value: str) -> str:
    value = EMAIL.sub("[ПОЧТА]", value)
    value = LABELLED_ID.sub(r"\1[ИДЕНТИФИКАТОР]", value)
    value = LABELLED_PHONE.sub(r"\1[НОМЕР ТЕЛЕФОНА]", value)
    value = PHONE.sub("[НОМЕР ТЕЛЕФОНА]", value)
    value = ADDRESS.sub("[АДРЕС]", value)
    value = LABELLED_ADDRESS.sub(r"\1[АДРЕС]", value)
    if not any(letter.isalpha() for letter in value):
        return value
    segmenter, tagger = _name_model()
    candidate = LOWERCASE_NAME.sub(lambda match: match[1] + match[2].title(), value)
    doc = Doc(candidate)
    doc.segment(segmenter)
    doc.tag_ner(tagger)
    for span in reversed(doc.spans):
        if span.type == "PER":
            value = value[:span.start] + "[ФИО]" + value[span.stop:]
    return value


def mask_payload(value: Any) -> Any:
    """Mask free text while retaining object keys, numeric timings and IDs."""
    if isinstance(value, str):
        return mask_text(value)
    if isinstance(value, list):
        return [mask_payload(item) for item in value]
    if isinstance(value, dict):
        return {
            key: _mask_aligned_words(item) if key == "words" and isinstance(item, list)
            and all(isinstance(word, dict) and isinstance(word.get("text"), str) for word in item)
            else mask_payload(item) if key not in {"id", "ids", "replyGroup", "kind", "severity", "speaker"} else item
            for key, item in value.items()
        }
    return value


def _mask_aligned_words(words: list[dict]) -> list[dict]:
    texts = [word["text"] for word in words]
    offsets, ends = [], []
    position = 0
    for text in texts:
        offsets.append(position)
        ends.append(position + len(text))
        position += len(text) + 1
    source = " ".join(texts)
    masked = mask_text(source)
    affected = set()
    if masked != source:
        for tag, start, end, _, _ in SequenceMatcher(None, source, masked).get_opcodes():
            if tag != "equal" and end > start:
                affected.update(range(bisect_right(ends, start), bisect_left(offsets, end)))
    return [{**word, "text": "[СКРЫТО]"} if index in affected else word for index, word in enumerate(words)]


def mask_cloud_messages(messages: list[dict[str, str]]) -> list[dict[str, str]]:
    safe = []
    for message in messages:
        if message["role"] == "system":
            safe.append(message)
            continue
        content = message["content"]
        try:
            parsed = json.loads(content)
        except (ValueError, RecursionError):
            masked = mask_text(content)
        else:
            payload = mask_payload(parsed)
            masked = content if payload == parsed else json.dumps(payload, ensure_ascii=False, allow_nan=False)
        safe.append({**message, "content": masked})
    return safe
