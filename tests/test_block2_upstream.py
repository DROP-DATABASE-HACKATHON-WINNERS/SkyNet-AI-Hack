"""Real block1-v1 ready shapes through analyze; synthetic media and model seams.

Fixtures follow core/block1.py on dima_a1_blok1, including sentence-relative
Python Unicode offsets and measured-word-only partial bounds. No ASR or network.
"""

import copy
import io
import socket
import wave

import numpy as np
import pytest

from core.block2 import service
from core.block2.errors import InvalidInput, UpstreamFailure
from core.block2.upstream import prepare_block1


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("upstream tests must never contact a model or network")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


def bounds(words):
    measured = [word for word in words if word["start_ms"] is not None]
    return {
        "start_ms": min(word["start_ms"] for word in measured) if measured else None,
        "end_ms": max(word["end_ms"] for word in measured) if measured else None,
        "timing_status": "available"
        if measured and len(measured) == len(words)
        else "partial"
        if measured
        else "unavailable",
    }


def sentence(tokens=(("Спасибо,", 0, 400), ("понятно!", 500, 1000))):
    words, cursor = [], 0
    for text, start, end in tokens:
        words.append(
            {
                "text": text,
                "start_ms": start,
                "end_ms": end,
                "char_start": cursor,
                "char_end": cursor + len(text),
                "timing_status": "available" if start is not None else "unavailable",
            }
        )
        cursor += len(text) + 1
    return {
        "text": " ".join(word["text"] for word in words),
        "words": words,
        **bounds(words),
    }


def utterance(role="operator", speaker="SPEAKER_00", sentences=None):
    if sentences is None:
        sentences = [sentence()]
    words = [word for part in sentences for word in part["words"]]
    return {
        "speaker_id": speaker,
        "role": role,
        "text": "".join(part["text"] for part in sentences),
        "sentences": sentences,
        **bounds(words),
    }


def ready(utterances=None, *, mode="mixed", channels=1, duration=3000):
    return {
        "version": "block1-v1",
        "mode": mode,
        "duration_ms": duration,
        "sample_rate": 16000,
        "source_channels": channels,
        "role_label_version": "test-role-label-v1",
        "utterances": [utterance()] if utterances is None else utterances,
        "warnings": [],
    }


def wav(channels=1, rate=16000):
    values = np.full((3 * rate, channels), 4096, dtype="<i2")
    if channels == 2:
        values[:, 1] = 16384
    stream = io.BytesIO()
    with wave.open(stream, "wb") as output:
        output.setnchannels(channels)
        output.setsampwidth(2)
        output.setframerate(rate)
        output.writeframes(values.tobytes())
    return stream.getvalue()


@pytest.fixture
def models(monkeypatch):
    events, audio_calls, text_calls = [], [], []

    def score_audio(samples, rate):
        events.append("audio")
        assert samples.ndim == 1 and rate == 16000 and np.isfinite(samples).all()
        audio_calls.append(samples.copy())
        return {
            name: 0.9 if name == "neutral" else 0.025
            for name in ("angry", "neutral", "positive", "sad", "other")
        }

    def score_text(rows):
        events.append("text")
        text_calls.append(copy.deepcopy(rows))
        return {
            row["id"]: {
                "id": row["id"],
                "text_score": 0.5,
                "basis": "explicit",
                "quote": row["text"],
            }
            for row in rows
        }

    monkeypatch.setattr(service, "score_audio", score_audio)
    monkeypatch.setattr(service, "score_text", score_text)
    return events, audio_calls, text_calls


def test_real_ready_mixed_preserves_text_words_roles_and_source_order(models):
    data = ready(
        [
            utterance("customer", "SPEAKER_01", [sentence((("Да.", 1500, 2000),))]),
            utterance(),
        ]
    )
    before = copy.deepcopy(data)
    result = service.analyze(wav(), data)
    events, audio, text = models
    assert data == before
    assert events == ["audio", "audio", "text"]
    assert len(audio) == 2 and len(text) == 1
    assert [row["role"] for row in result["segments"]] == ["customer", "operator"]
    assert [row["speaker_id"] for row in result["segments"]] == [
        "SPEAKER_01",
        "SPEAKER_00",
    ]
    assert all(row["S"] == pytest.approx(0.35) for row in result["segments"])
    assert [word["id"] for word in result["words"]] == [1, 2, 3]
    assert [word["time"] for word in result["words"]] == [1.5, 0, 0.5]
    assert [word["text"] for word in result["words"]] == ["Да.", "Спасибо,", "понятно!"]
    assert result["words"][0] == {
        "id": 1,
        "speaker": "customer",
        "time": 1.5,
        "start_ms": 1500,
        "end_ms": 2000,
        "text": "Да.",
        "emotion": pytest.approx(0.35),
    }
    assert (
        result["segments"][1]["words"] == data["utterances"][1]["sentences"][0]["words"]
    )
    assert result["word_omissions"] == []
    assert result["word_projection"]["emotion_scope"] == "sentence"
    assert result["word_projection"]["complete"] is True
    assert result["upstream"]["analysis_layout"] == "mixed"
    assert (
        service.analyze(wav(), data)["segments"][0]["id"] == result["segments"][0]["id"]
    )


def test_attested_separate_overlaps_keep_correct_physical_channels(models):
    data = ready(
        [
            utterance("operator", "channel_0"),
            utterance("customer", "channel_1"),
        ],
        mode="separate",
        channels=2,
    )
    result = service.analyze(wav(2), data, "operator_customer")
    assert all(row["A"] == 0 for row in result["segments"])
    assert np.allclose(models[1][0], 0.125)
    assert np.allclose(models[1][1], 0.5)
    assert result["upstream"]["analysis_layout"] == "operator_customer"


@pytest.mark.parametrize("same_role", [False, True])
def test_mixed_overlapping_speakers_never_receive_audio(models, same_role):
    result = service.analyze(
        wav(),
        ready(
            [
                utterance(),
                utterance("operator" if same_role else "customer", "SPEAKER_01"),
            ]
        ),
    )
    assert models[1] == []
    assert all(
        row["A"] is None and row["audio_reason"] == "mixed_overlap"
        for row in result["segments"]
    )


def test_all_untimed_preserves_nullable_text_and_explicit_word_omissions(models):
    part = sentence((("Текст", None, None), ("сохранён.", None, None)))
    data = ready([utterance(sentences=[part])])
    data["warnings"] = ["word_timing_unavailable"]
    result = service.analyze(wav(), data)
    assert models[0] == ["text"]
    assert models[2][0][0]["start_ms"] is None
    assert models[2][0][0]["end_ms"] is None
    row = result["segments"][0]
    assert row["text"] == part["text"] and row["words"] == part["words"]
    assert row["start_ms"] is row["end_ms"] is row["A"] is None
    assert row["S"] == 0.5 and row["audio_reason"] == "uncertain_timing"
    assert result["words"] == []
    assert [word["text"] for word in result["word_omissions"]] == ["Текст", "сохранён."]
    assert result["word_projection"]["omitted_count"] == 2
    assert result["word_projection"]["complete"] is False
    assert result["upstream"]["warnings"] == data["warnings"]


@pytest.mark.parametrize("status", ["partial", "unavailable"])
def test_unbounded_mixed_turn_blocks_even_distant_other_turns(models, status):
    first = ("Есть", 0, 400) if status == "partial" else ("Есть", None, None)
    uncertain = utterance(sentences=[sentence((first, ("ещё.", None, None)))])
    certain = utterance("customer", "SPEAKER_01", [sentence((("Ответ.", 2000, 2500),))])
    result = service.analyze(wav(), ready([uncertain, certain]))
    assert models[1] == []
    assert result["segments"][0]["audio_reason"] == "uncertain_timing"
    assert result["segments"][1]["audio_reason"] == "mixed_unbounded_timing"
    assert result["segments"][0]["timing_status"] == status
    assert result["words"][-1]["time"] == 2
    assert result["word_projection"]["omitted_count"] == (
        1 if status == "partial" else 2
    )


def test_separate_uncertain_channel_does_not_poison_certain_other_channel(models):
    uncertain = utterance(
        "operator", "channel_0", [sentence((("Да", 0, 400), ("ещё", None, None)))]
    )
    certain = utterance("customer", "channel_1")
    result = service.analyze(
        wav(2),
        ready([uncertain, certain], mode="separate", channels=2),
        "operator_customer",
    )
    assert len(models[1]) == 1 and np.allclose(models[1][0], 0.5)
    assert result["segments"][0]["A"] is None
    assert result["segments"][1]["A"] == 0
    assert result["words"][0]["text"] == "Да"
    assert result["words"][0]["time"] == 0


def test_partial_parent_does_not_promote_measured_sentence_to_full_utterance(models):
    measured, missing = (
        sentence((("Да.", 0, 400),)),
        sentence((("Потом.", None, None),)),
    )
    measured["text"] += " "
    data = ready([utterance(sentences=[measured, missing])])
    result = service.analyze(wav(), data)
    assert models[1] == []
    assert [row["timing_status"] for row in result["segments"]] == [
        "available",
        "unavailable",
    ]
    assert all(
        row["utterance_timing_status"] == "partial" for row in result["segments"]
    )
    assert "".join(row["text"] for row in result["segments"]) == "Да. Потом."


def test_conflicting_speaker_roles_preserved_but_never_routed(models):
    data = ready(
        [
            utterance(),
            utterance("customer", "SPEAKER_00", [sentence((("Нет.", 1500, 2000),))]),
        ]
    )
    result = service.analyze(wav(), data)
    assert models[1] == []
    assert [row["role"] for row in result["segments"]] == ["operator", "customer"]
    assert all(
        row["audio_reason"] == "conflicting_speaker_role" for row in result["segments"]
    )


@pytest.mark.parametrize(
    "role,speaker,reason",
    [
        ("unknown", "SPEAKER_00", "unknown_role"),
        ("operator", "unknown", "unknown_speaker"),
    ],
)
def test_no_role_or_speaker_inference(models, role, speaker, reason):
    result = service.analyze(wav(), ready([utterance(role, speaker)]))
    assert models[1] == []
    assert result["segments"][0]["role"] == role
    assert result["segments"][0]["speaker_id"] == speaker
    assert result["segments"][0]["audio_reason"] == reason
    assert result["words"][0]["speaker"] == role


def test_reversed_channel_roles_rejected_not_silently_swapped(models):
    data = ready(
        [
            utterance("customer", "channel_0"),
            utterance("operator", "channel_1"),
        ],
        mode="separate",
        channels=2,
    )
    with pytest.raises(InvalidInput, match="channel roles"):
        service.analyze(wav(2), data, "operator_customer")
    assert models[0] == []


def test_mixed_source_metadata_cannot_be_promoted_to_separate(models):
    with pytest.raises(InvalidInput, match="separate metadata"):
        service.analyze(wav(2), ready(channels=2), "operator_customer")
    assert models[0] == []


@pytest.mark.parametrize("metadata", [{"source_channels": 2}, {"duration_ms": 3002}])
def test_source_metadata_checked_even_when_all_words_untimed(models, metadata):
    data = ready([utterance(sentences=[sentence((("Нет времени.", None, None),))])])
    data.update(metadata)
    with pytest.raises(InvalidInput, match="does not match"):
        service.analyze(wav(), data)
    assert models[0] == []


@pytest.mark.parametrize("bad_audio", [b"", b"not WAV", b"RIFF0000WAVE"])
def test_invalid_audio_rejected_before_text_even_when_entirely_untimed(
    models, bad_audio
):
    data = ready([utterance(sentences=[sentence((("Текст.", None, None),))])])
    with pytest.raises(InvalidInput):
        service.analyze(bad_audio, data)
    assert models[0] == []


def test_full_media_scan_not_skipped_when_entire_transcript_is_untimed(models):
    import soundfile as sf

    samples = np.zeros(3 * 16000, dtype=np.float32)
    samples[-1] = np.nan
    stream = io.BytesIO()
    sf.write(stream, samples, 16000, format="WAV", subtype="FLOAT")
    data = ready([utterance(sentences=[sentence((("Текст.", None, None),))])])
    with pytest.raises(InvalidInput, match="nonfinite"):
        service.analyze(stream.getvalue(), data)
    assert models[0] == []


def test_failure_in_later_rich_audio_unit_prevents_any_text_call(models, monkeypatch):
    calls = []
    original = service.score_audio

    def fail_second(samples, rate):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("synthetic model failure")
        return original(samples, rate)

    monkeypatch.setattr(service, "score_audio", fail_second)
    data = ready(
        [
            utterance(),
            utterance("customer", "SPEAKER_01", [sentence((("Ответ.", 2000, 2500),))]),
        ]
    )
    with pytest.raises(UpstreamFailure):
        service.analyze(wav(), data)
    assert len(calls) == 2 and models[2] == []


def test_block1_analysis_rate_not_mistaken_for_source_file_rate(models):
    assert service.analyze(wav(rate=44100), ready())["segments"][0]["A"] == 0
    assert len(models[1][0]) == 16000


@pytest.mark.parametrize(
    "path,value",
    [
        (("version",), "probe-v1.1"),
        (("duration_ms",), True),
        (("source_channels",), 3),
        (("sample_rate",), 44100),
        (("warnings",), {}),
        (("utterances",), {}),
        (("utterances", 0, "role"), "client"),
        (("utterances", 0, "start_ms"), 1),
        (("utterances", 0, "text"), "Lost text"),
        (("utterances", 0, "sentences", 0, "timing_status"), "partial"),
        (("utterances", 0, "sentences", 0, "words", 0, "char_end"), 1),
        (("utterances", 0, "sentences", 0, "words", 0, "text"), "Different"),
        (("utterances", 0, "sentences", 0, "words", 0, "start_ms"), None),
        (("utterances", 0, "sentences", 0, "words", 0, "start_ms"), True),
        (("utterances", 0, "sentences", 0, "words", 0, "timing_status"), "unavailable"),
    ],
)
def test_malformed_rich_input_fails_before_scorers(models, path, value):
    data = ready()
    target = data
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(InvalidInput):
        service.analyze(wav(), data)
    assert models[0] == []


def test_python_unicode_offsets_not_utf16_and_no_retokenization(models):
    part = sentence((("😀Да,", 0, 400), ("ещё!", 500, 1000)))
    assert part["words"][1]["char_start"] == 5
    result = service.analyze(wav(), ready([utterance(sentences=[part])]))
    assert result["segments"][0]["words"] == part["words"]
    assert [word["text"] for word in result["words"]] == ["😀Да,", "ещё!"]


def test_measured_words_with_uncertain_emotion_remain_in_projection(
    models, monkeypatch
):
    monkeypatch.setattr(
        service,
        "score_audio",
        lambda samples, rate: {
            label: 0.9 if label == "angry" else 0.025
            for label in ("angry", "neutral", "positive", "sad", "other")
        },
    )
    result = service.analyze(wav(), ready())
    assert result["segments"][0]["reason"] == "conflict"
    assert all(word["emotion"] is None for word in result["words"])
    assert result["word_omissions"] == []


def test_empty_ready_transcript_validates_audio_without_model_calls(models):
    result = service.analyze(wav(), ready([]))
    assert result["segments"] == result["words"] == result["word_omissions"] == []
    assert models[0] == []
    with pytest.raises(InvalidInput):
        service.analyze(b"bad", ready([]))


@pytest.mark.parametrize("published", [False, True])
def test_existing_array_identity_layout_and_scorer_api_unchanged(models, published):
    data = [
        {"at": 0, "end": 1, "speaker": "Оператор", "text": "Да."}
        if published
        else {
            "id": "natural-id",
            "role": "operator",
            "start_ms": 0,
            "end_ms": 1000,
            "text": "Да.",
        }
    ]
    result = service.analyze(wav(2), data, "mixed")
    assert result["segments"][0]["id"] == (
        "published-0001" if published else "natural-id"
    )
    assert "words" not in result and "upstream" not in result
    assert models[0] == ["audio", "text"]
    assert np.allclose(models[1][0], 0.3125)


def test_ready_wrapper_and_oversized_sentence_count_rejected():
    with pytest.raises(InvalidInput):
        prepare_block1({"payload": ready()})
    with pytest.raises(InvalidInput):
        prepare_block1(ready([utterance()] * 301))
