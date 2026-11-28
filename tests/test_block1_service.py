"""Public service contract with synthetic PCM/model outputs; never use a GPU."""

from __future__ import annotations

import json
import numbers
import re
import struct
import sys
import wave
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core import block1 as service
from core import block1_runtime as runtime


@numbers.Real.register
class _RealScalar:
    """Virtual Real that requires conversion before arithmetic/serialization."""

    def __init__(self, value):
        self.value = value

    def __float__(self):
        return float(self.value)


@pytest.fixture
def boundary(tmp_path, monkeypatch):
    state = SimpleNamespace(
        source=tmp_path / "synthetic.wav", tracks=[], turns=[], calls=[]
    )
    pcm = struct.pack("<2h", 1000, 3000) * service.SAMPLE_RATE

    def decode(source, mode):
        assert source == state.source
        assert mode in ("mixed", "separate")
        return pcm, 2, 1000

    def infer(phase, paths, model_dir):
        assert model_dir == tmp_path
        decoded = []
        for path in paths:
            assert path != state.source
            with wave.open(str(path), "rb") as stream:
                assert stream.getnchannels() == 1
                assert stream.getsampwidth() == 2
                assert stream.getframerate() == service.SAMPLE_RATE
                decoded.append(stream.readframes(stream.getnframes()))
        state.calls.append((phase, list(paths), decoded))
        return state.tracks if phase == "asr" else state.turns

    monkeypatch.setattr(service, "_decode", decode)
    monkeypatch.setattr(service, "_infer", infer)
    monkeypatch.setenv("BLOCK1_ASR_DIR", str(tmp_path))
    monkeypatch.setenv("BLOCK1_DIAR_DIR", str(tmp_path))
    return state


def _word(text, start, end):
    return {"text": text, "start_ms": start, "end_ms": end}


def _words(result):
    return [
        word
        for utterance in result["utterances"]
        for sentence in utterance["sentences"]
        for word in sentence["words"]
    ]


def _run_model_times(boundary, monkeypatch, start, end):
    """Exercise the real ASR adapter and JSON worker boundary with a fake model."""
    worker_results = []

    class Model:
        def __init__(self, path, **kwargs):
            assert kwargs["device"] == "cuda"
            assert kwargs["local_files_only"] is True

        def transcribe(self, path, **kwargs):
            assert kwargs["word_timestamps"] is True
            assert kwargs["vad_filter"] is False
            word = SimpleNamespace(word=" Привет!", start=start, end=end)
            return iter([SimpleNamespace(text=" Привет!", words=[word])]), None

    def infer(phase, paths, model_dir):
        assert phase == "asr"  # separate must not request diarization
        tracks = runtime.asr_sentences(paths, model_dir)
        worker_results.extend(tracks)
        # This would fail if numpy/fake scalars escaped the adapter unchanged.
        return json.loads(json.dumps(tracks, allow_nan=False))

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=Model))
    # Do not even query a pre-imported torch CUDA allocator during cleanup.
    monkeypatch.setattr(runtime, "_release_models", Mock())
    monkeypatch.setattr(service, "_infer", infer)
    result = service.transcribe_audio(boundary.source, "separate", "operator")
    return result, worker_results


def test_real_scalars_become_native_floats_before_json(boundary, monkeypatch):
    result, tracks = _run_model_times(
        boundary, monkeypatch, _RealScalar(0.125), _RealScalar(0.25)
    )
    for track in tracks:
        word = track[0]["words"][0]
        assert type(word["start_ms"]) is float
        assert type(word["end_ms"]) is float
        assert (word["start_ms"], word["end_ms"]) == (125.0, 250.0)
    assert all((w["start_ms"], w["end_ms"]) == (125, 250) for w in _words(result))
    assert all(u["timing_status"] == "available" for u in result["utterances"])


@pytest.mark.parametrize("dtype", ["float32", "float64"])
def test_numpy_scalar_times_survive_service_boundary(boundary, monkeypatch, dtype):
    numpy = pytest.importorskip("numpy")
    scalar = getattr(numpy, dtype)
    result, tracks = _run_model_times(
        boundary, monkeypatch, scalar(0.125), scalar(0.25)
    )
    for track in tracks:
        assert type(track[0]["words"][0]["start_ms"]) is float
        assert type(track[0]["words"][0]["end_ms"]) is float
    assert all((w["start_ms"], w["end_ms"]) == (125, 250) for w in _words(result))


@pytest.mark.parametrize("invalid", [True, None, "0.125", float("nan"), float("inf"), 1e308])
def test_invalid_model_scalar_keeps_text_without_fabricated_timing(
    boundary, monkeypatch, invalid
):
    result, tracks = _run_model_times(boundary, monkeypatch, invalid, 0.25)
    assert all(track[0]["words"][0]["start_ms"] is None for track in tracks)
    assert all(u["text"] == " Привет!" for u in result["utterances"])
    assert all(u["timing_status"] == "unavailable" for u in result["utterances"])
    assert all(w["start_ms"] is w["end_ms"] is None for w in _words(result))


@pytest.mark.parametrize("untimed", [(), (0,), (1,), (2,), (0, 2), (0, 1, 2)])
def test_utterance_bounds_use_only_measured_words(boundary, untimed):
    bounds = [(100, 200), (400, 500), (700, 800)]
    words = [
        _word(text, *(bounds[index] if index not in untimed else (450, 450)))
        for index, text in enumerate([" До,", " э…", " после!"])
    ]
    boundary.tracks = [[{"text": " До, э… после!", "words": words}], []]
    result = service.transcribe_audio(boundary.source, "separate", "customer")
    utterance, = result["utterances"]
    measured = [pair for index, pair in enumerate(bounds) if index not in untimed]
    expected = (
        (min(a for a, _ in measured), max(b for _, b in measured))
        if measured else (None, None)
    )
    assert (utterance["start_ms"], utterance["end_ms"]) == expected
    assert utterance["timing_status"] == (
        "available" if not untimed else "partial" if measured else "unavailable"
    )
    assert utterance["text"] == " До, э… после!"
    assert utterance["speaker_id"] == "channel_0"
    assert utterance["role"] == "customer"
    assert [w["text"] for w in _words(result)] == ["До,", "э…", "после!"]
    for index, word in enumerate(_words(result)):
        if index in untimed:
            assert word["start_ms"] is word["end_ms"] is None
            assert word["timing_status"] == "unavailable"
        else:
            assert (word["start_ms"], word["end_ms"]) == bounds[index]


def test_mixed_uses_only_mix_and_keeps_unknown_words_in_recognition_order(boundary):
    text = "  Привет, э… 🙂 да!"
    boundary.tracks = [[{"text": text, "words": [
        _word(" Привет,", 0, 100), _word(" э…", 100, 100),
        _word(" 🙂", 200, 260), _word(" да!", 300, 400),
    ]}]]
    boundary.turns = [
        (0, 100, "voice_z"), (200, 300, "voice_a"),
        (300, 350, "voice_z"), (350, 400, "voice_a"),
    ]
    result = service.transcribe_audio(boundary.source, left_role="operator")
    assert result["mode"] == "mixed"
    assert [u["speaker_id"] for u in result["utterances"]] == [
        "voice_z", "unknown", "voice_a", "unknown"
    ]
    assert all(u["role"] == "unknown" for u in result["utterances"])
    assert "left_role_ignored_for_mixed" in result["warnings"]
    assert "".join(u["text"] for u in result["utterances"]) == text
    assert [w["text"] for w in _words(result)] == ["Привет,", "э…", "🙂", "да!"]
    assert _words(result)[1]["start_ms"] is _words(result)[1]["end_ms"] is None
    assert [call[0] for call in boundary.calls] == ["asr", "diar"]
    assert boundary.calls[0][1] == boundary.calls[1][1]
    assert boundary.calls[0][2] == [struct.pack("<h", 2000) * service.SAMPLE_RATE]


def test_mixed_unassigned_speaker_retains_partial_measured_bounds(boundary):
    boundary.tracks = [[{"text": " До, э… после!", "words": [
        _word(" До,", 100, 200), _word(" э…", None, None),
        _word(" после!", 700, 800),
    ]}]]
    boundary.turns = []
    result = service.transcribe_audio(boundary.source)
    utterance, = result["utterances"]
    assert utterance["speaker_id"] == utterance["role"] == "unknown"
    assert (utterance["start_ms"], utterance["end_ms"]) == (100, 800)
    assert utterance["timing_status"] == "partial"
    assert [w["text"] for w in _words(result)] == ["До,", "э…", "после!"]
    assert _words(result)[1]["start_ms"] is _words(result)[1]["end_ms"] is None


@pytest.mark.parametrize("left_role", ["operator", "customer", "unknown"])
def test_separate_routes_two_tracks_without_diarization(boundary, monkeypatch, left_role):
    monkeypatch.delenv("BLOCK1_DIAR_DIR")
    boundary.tracks = [
        [{"text": "Алло.", "words": [_word("Алло.", 100, 500)]}],
        [{"text": "Да.", "words": [_word("Да.", 200, 300)]}],
    ]
    result = service.transcribe_audio(boundary.source, "separate", left_role)
    utterances = result["utterances"]
    assert [u["speaker_id"] for u in utterances] == ["channel_0", "channel_1"]
    other_role = {"operator": "customer", "customer": "operator", "unknown": "unknown"}
    assert [u["role"] for u in utterances] == [left_role, other_role[left_role]]
    assert utterances[0]["end_ms"] > utterances[1]["start_ms"]  # retain overlap
    assert [call[0] for call in boundary.calls] == ["asr"]
    assert boundary.calls[0][2] == [
        struct.pack("<h", value) * service.SAMPLE_RATE for value in (1000, 3000)
    ]


def test_unicode_codepoint_offsets_and_zero_duration_token_are_lossless(boundary):
    text = " 🙂 Ё\u0308ж, «да»!"
    boundary.tracks = [[{"text": text, "words": [
        _word(" 🙂", 100, 200), _word(" Ё\u0308ж,", 300, 300),
        _word(" «да»!", 800, 900),
    ]}], []]
    result = service.transcribe_audio(boundary.source, "separate", "unknown")
    utterance, = result["utterances"]
    assert utterance["text"] == text
    assert utterance["timing_status"] == "partial"
    assert (utterance["start_ms"], utterance["end_ms"]) == (100, 900)
    sentence, = utterance["sentences"]
    assert sentence["text"] == text
    assert [(w["char_start"], w["char_end"]) for w in sentence["words"]] == [
        (1, 2), (3, 7), (8, 13)
    ]
    for word in sentence["words"]:
        assert text[word["char_start"]:word["char_end"]] == word["text"]
    zero = sentence["words"][1]
    assert zero["text"] == "Ё\u0308ж,"
    assert zero["start_ms"] is zero["end_ms"] is None
    assert zero["timing_status"] == "unavailable"
    json.dumps(result, ensure_ascii=False, allow_nan=False)


def _timed_text(text, offset=0):
    return {"text": text, "words": [
        _word(match.group(), offset + (index + 1) * 20, offset + (index + 1) * 20 + 10)
        for index, match in enumerate(re.finditer(r"\S+", text))
    ]}


def _assert_sentence_roundtrip(utterance):
    assert "".join(s["text"] for s in utterance["sentences"]) == utterance["text"]
    for sentence in utterance["sentences"]:
        for word in sentence["words"]:
            assert sentence["text"][word["char_start"]:word["char_end"]] == word["text"]


@pytest.mark.parametrize("mode", ["separate", "mixed"])
def test_multiple_sentences_do_not_split_the_utterance(boundary, mode):
    text = "  Здравствуйте. Как дела? Всё хорошо! До связи… Завтра позвоню."
    original = _timed_text(text)
    boundary.tracks = [[original], []] if mode == "separate" else [[original]]
    boundary.turns = [(0, 1000, "voice_a")]
    result = service.transcribe_audio(boundary.source, mode)
    utterance, = result["utterances"]
    assert utterance["speaker_id"] == ("channel_0" if mode == "separate" else "voice_a")
    assert [s["text"] for s in utterance["sentences"]] == [
        "  Здравствуйте. ", "Как дела? ", "Всё хорошо! ", "До связи… ", "Завтра позвоню."
    ]
    assert [(w["text"], w["start_ms"], w["end_ms"]) for w in _words(result)] == [
        (w["text"], w["start_ms"], w["end_ms"]) for w in original["words"]
    ]
    assert all(s["timing_status"] == "available" for s in utterance["sentences"])
    _assert_sentence_roundtrip(utterance)


@pytest.mark.parametrize(("text", "expected"), [
    ("В г. Москве ул. Ленина, д. 3. Всё верно.",
     ["В г. Москве ул. Ленина, д. 3. ", "Всё верно."]),
    ("И. И. Иванов подключит тариф. Он перезвонит.",
     ["И. И. Иванов подключит тариф. ", "Он перезвонит."]),
    ("И.И. Иванов подключит тариф. Он перезвонит.",
     ["И.И. Иванов подключит тариф. ", "Он перезвонит."]),
    ("Тариф, т. е. Интернет и ТВ, доступен. Хорошо.",
     ["Тариф, т. е. Интернет и ТВ, доступен. ", "Хорошо."]),
    ("Напр. Москва подходит. Далее.", ["Напр. Москва подходит. ", "Далее."]),
    ("Цена 3.14 руб. за месяц. Да.", ["Цена 3.14 руб. за месяц. ", "Да."]),
    ("Число 3.14. Дальше.", ["Число 3.14. ", "Дальше."]),
    ("Сайт example.ru работает. Да.", ["Сайт example.ru работает. ", "Да."]),
    ("Подождите... Сейчас проверю.", ["Подождите... ", "Сейчас проверю."]),
    ("Да… наверное, позже. Сейчас?", ["Да… наверное, позже. ", "Сейчас?"]),
    ("Вопрос? да, понял! спасибо.", ["Вопрос? ", "да, понял! ", "спасибо."]),
    ("«Да!»\n\t«Хорошо?»  Всё готово.", ["«Да!»\n\t", "«Хорошо?»  ", "Всё готово."]),
    ("Да . » Теперь.", ["Да . » ", "Теперь."]),
    ("Пример. продолжение без заглавной.", ["Пример. продолжение без заглавной."]),
    ("ТВ и т. д. Новый вопрос?", ["ТВ и т. д. Новый вопрос?"]),
    ("« Да! » « Хорошо. »", ["« Да! » ", "« Хорошо. »"]),
    ("(Да!)\t[Хорошо?]  Всё.", ["(Да!)\t", "[Хорошо?]  ", "Всё."]),
])
def test_conservative_sentence_punctuation_and_abbreviations(boundary, text, expected):
    boundary.tracks = [[_timed_text(text)], []]
    result = service.transcribe_audio(boundary.source, "separate")
    utterance, = result["utterances"]
    assert [s["text"] for s in utterance["sentences"]] == expected
    _assert_sentence_roundtrip(utterance)


def test_sentence_unicode_offsets_and_partial_bounds_are_measured_only(boundary):
    text = " 🙂 Ё\u0308ж. Нет времени! Всё. "
    boundary.tracks = [[{"text": text, "words": [
        _word("🙂", 100, 200), _word("Ё\u0308ж.", None, None),
        _word("Нет", None, None), _word("времени!", 400, 400),
        _word("Всё.", 800, 900),
    ]}], []]
    result = service.transcribe_audio(boundary.source, "separate", "operator")
    utterance, = result["utterances"]
    assert utterance["text"] == text
    assert (utterance["start_ms"], utterance["end_ms"], utterance["timing_status"]) == (
        100, 900, "partial"
    )
    assert [s["text"] for s in utterance["sentences"]] == [" 🙂 Ё\u0308ж. ", "Нет времени! ", "Всё. "]
    assert [(s["start_ms"], s["end_ms"], s["timing_status"]) for s in utterance["sentences"]] == [
        (100, 200, "partial"), (None, None, "unavailable"), (800, 900, "available")
    ]
    assert [(w["char_start"], w["char_end"]) for w in utterance["sentences"][0]["words"]] == [
        (1, 2), (3, 7)
    ]
    assert utterance["sentences"][1]["words"][0]["char_start"] == 0
    assert all(w["start_ms"] is w["end_ms"] is None for w in utterance["sentences"][1]["words"])
    _assert_sentence_roundtrip(utterance)


def test_sentence_splitting_preserves_speaker_and_asr_turn_boundaries(boundary):
    text = "Да. Всё хорошо. Нет. Всё плохо."
    boundary.tracks = [[_timed_text(text)]]
    boundary.turns = [(0, 75, "a"), (75, 1000, "b")]
    result = service.transcribe_audio(boundary.source)
    assert [u["speaker_id"] for u in result["utterances"]] == ["a", "b"]
    assert [u["text"] for u in result["utterances"]] == ["Да. Всё хорошо. ", "Нет. Всё плохо."]
    assert [len(u["sentences"]) for u in result["utterances"]] == [2, 2]
    for utterance in result["utterances"]:
        _assert_sentence_roundtrip(utterance)

    boundary.tracks = [[_timed_text("Да. Хорошо."), _timed_text("Нет. Плохо.", 100)], []]
    result = service.transcribe_audio(boundary.source, "separate")
    assert [u["text"] for u in result["utterances"]] == ["Да. Хорошо.", "Нет. Плохо."]
    assert [len(u["sentences"]) for u in result["utterances"]] == [2, 2]
