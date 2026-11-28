from dataclasses import dataclass
from types import SimpleNamespace

from core.mono_roles import infer_role, mono_turns


@dataclass
class Segment:
    start: float
    end: float
    text: str
    words: list


def test_two_roles_share_one_asr_segment():
    words = [SimpleNamespace(word=" Чем могу вам помочь?", start=0, end=2),
             SimpleNamespace(word=" У меня пропал интернет.", start=2.4, end=4)]
    segment = Segment(0, 4, "".join(w.word for w in words), words)
    turns = list(mono_turns(segment))
    assert [(part.start, part.end, role) for part, role in turns] == [
        (0, 2, "operator"), (2.4, 4, "client")]
    assert [word for part, _ in turns for word in part.words] == words


def test_ambiguous_or_generic_text_has_no_role():
    assert infer_role("Добрый день") == "unknown"
    assert infer_role("Чем могу вам помочь, у меня пропал интернет") == "unknown"
