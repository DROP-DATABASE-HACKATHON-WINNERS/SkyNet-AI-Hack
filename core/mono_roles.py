"""Conservative text-based role cues for Russian mono support calls."""
import re
from dataclasses import replace

_OPERATOR = re.compile(
    r"\b(?:чем (?:я )?могу (?:вам )?помочь|служба поддержки[, ]+(?:компании|оператор|меня зовут)"
    r"|назовите[, ]+(?:пожалуйста[, ]+)?(?:номер договора|адрес подключения)"
    r"|проверю (?:ваш договор|вашу заявку|возможность подключения)"
    r"|могу предложить вам тариф)\b"
)
_CLIENT = re.compile(
    r"\b(?:у меня (?:не работает интернет|пропал интернет|нет интернета)"
    r"|хочу (?:подключить интернет|сменить тариф|расторгнуть договор)"
    r"|сколько (?:я (?:плачу|буду платить)|будет стоить подключение)"
    r"|мой номер договора)\b"
)


def infer_role(text):
    normalized = " ".join(text.casefold().replace("ё", "е").split())
    operator = _OPERATOR.search(normalized)
    client = _CLIENT.search(normalized)
    if operator and not client:
        return "operator"
    if client and not operator:
        return "client"
    return "unknown"


def mono_turns(segment):
    """Whisper can put both sides of a conversation into one segment."""
    if not segment.words:
        yield segment, infer_role(segment.text)
        return
    groups = []
    for word in segment.words:
        if not groups or re.search(r"[.!?…][»\"]?$", groups[-1][-1].word.strip()):
            groups.append([])
        groups[-1].append(word)
    for words in groups:
        if len(groups) == 1:
            part = segment
        else:
            body = "".join(word.word for word in words).strip()
            part = replace(segment, start=words[0].start, end=words[-1].end,
                           words=words, text=body)
        yield part, infer_role(part.text)
