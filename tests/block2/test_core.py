"""Black-box checks for the Block 2 public contract, v1.1.

The implementation is imported inside tests so a missing module is a visible
test failure, not a collection error. Audio is synthetic; no recordings or
models are needed. Text rows use ``id`` for the target identifier; invalid rows
may abstain with None or raise a validation error (the spec does not choose).
"""

import pytest


def test_public_module_is_importable():
    import experiments.block2.core  # noqa: F401


@pytest.mark.parametrize(
    ("scores", "expected"),
    [
        ({"positive": 0.85, "neutral": 0.10, "angry": 0.05}, 1),
        ({"angry": 0.85, "neutral": 0.10, "positive": 0.05}, -1),
        ({"neutral": 0.85, "positive": 0.10, "angry": 0.05}, 0),
        ({"positive": 0.70, "neutral": 0.20, "angry": 0.10}, 1),
        ({"positive": 0.90, "angry": 0.70}, 1),
        ({"positive": 0.699, "neutral": 0.20, "angry": 0.101}, None),
        ({"positive": 0.80, "angry": 0.601}, None),
        ({"angry": 0.80, "neutral": 0.601}, None),
        ({"neutral": 0.80, "positive": 0.601}, None),
        ({"positive": 0.80, "angry": 0.80}, None),
        ({"sad": 0.90, "positive": 0.05, "neutral": 0.05}, None),
        ({"other": 0.90, "angry": 0.05, "neutral": 0.05}, None),
        ({"surprised": 0.90, "neutral": 0.10}, None),
    ],
    ids=[
        "positive",
        "angry",
        "neutral",
        "top1-inclusive",
        "margin-inclusive",
        "low-top1",
        "small-margin-positive",
        "small-margin-angry",
        "small-margin-neutral",
        "tied-top",
        "sad-abstains",
        "other-abstains",
        "unknown-label-abstains",
    ],
)
def test_audio_vote_public_decisions(scores, expected):
    from experiments.block2.core import audio_vote

    assert audio_vote(scores) == expected


def test_audio_vote_does_not_depend_on_dictionary_order():
    from experiments.block2.core import audio_vote

    assert audio_vote({"neutral": 0.10, "angry": 0.05, "positive": 0.85}) == 1


@pytest.mark.parametrize(
    ("t", "a", "expected"),
    [
        (None, None, None),
        (-1, None, -1),
        (0, None, 0),
        (1, None, 1),
        (-0.5, None, -0.5),
        (0.5, None, 0.5),
        (None, -1, -0.5),
        (None, 1, 0.5),
        (None, 0, None),
        (-1, 1, None),
        (1, -1, None),
        (-1, -1, -1),
        (0, 0, 0),
        (1, 1, 1),
        (1, 0, 0.7),
        (-1, 0, -0.7),
        (0, 1, 0.3),
        (0, -1, -0.3),
    ],
)
def test_fuse_defaults_and_missing_votes(t, a, expected):
    from experiments.block2.core import fuse

    actual = fuse(t, a)
    if expected is None:
        assert actual is None
    else:
        assert actual == pytest.approx(expected)


@pytest.mark.parametrize(("t", "a"), [(0.5, -1), (-0.5, 1)])
def test_fuse_default_conflict_equality(t, a):
    from experiments.block2.core import fuse

    assert fuse(t, a) is None
    assert fuse(t, a, delta=1.5) is None
    assert fuse(t, a, delta=2) == pytest.approx(0.7 * t + 0.3 * a)


@pytest.mark.parametrize(("t", "a"), [(1, -1), (-1, 1)])
def test_fuse_disagreement_cutoff_is_inclusive(t, a):
    from experiments.block2.core import fuse

    assert fuse(t, a, delta=1.5) is None
    assert fuse(t, a, delta=2) is None


def test_fuse_respects_custom_weight_and_delta():
    from experiments.block2.core import fuse

    assert fuse(1, 0, w=0.25) == pytest.approx(0.25)
    assert fuse(0, 1, w=0.25) == pytest.approx(0.75)
    assert fuse(1, 0, delta=1.5) == pytest.approx(0.7)
    assert fuse(1, 0, delta=2) == pytest.approx(0.7)
    assert fuse(1, 0, w=0.0) == 0
    assert fuse(1, 0, w=1.0) == 1
    assert fuse(None, -1, w=0.0) == -0.5
    assert fuse(1, None, w=0.0) == 1


@pytest.mark.parametrize(
    ("score", "basis", "quote"),
    [
        (1, "explicit", "Спасибо, всё отлично!"),
        (-1, "explicit", "Я недоволен."),
        (1, "contextual", "Спасибо"),
        (-1, "contextual", "недоволен"),
        (0.5, "explicit", "Спасибо, всё отлично!"),
        (-0.5, "explicit", "Я недоволен."),
        (0.5, "contextual", "Спасибо"),
        (-0.5, "contextual", "недоволен"),
        (0, "factual", "Адрес: Лесная, 5."),
        (None, "unclear", ""),
    ],
)
def test_text_vote_accepts_valid_rows(score, basis, quote):
    from experiments.block2.core import text_vote

    row = {"id": "turn-7", "text_score": score, "basis": basis, "quote": quote}
    text = "Спасибо, всё отлично! Я недоволен. Адрес: Лесная, 5."
    assert text_vote("turn-7", text, row) == score


@pytest.mark.parametrize(
    "override",
    [
        {"id": "another-turn"},
        {"text_score": True},
        {"text_score": False},
        {"text_score": 2},
        {"text_score": -2},
        {"text_score": "1"},
        {"text_score": "positive"},
        {"text_score": 0.25},
        {"basis": "factual"},
        {"basis": "unclear"},
        {"basis": "unknown"},
        {"text_score": 0, "basis": "explicit"},
        {"text_score": 0, "basis": "contextual"},
        {"text_score": None, "basis": "explicit"},
        {"text_score": None, "basis": "factual"},
        {"quote": "Спасибо, всё прекрасно!"},
        {"quote": "спасибо, всё отлично!"},
        {"quote": "Спасибо,  всё отлично!"},
    ],
    ids=[
        "wrong-id",
        "bool-true",
        "bool-false",
        "score-too-high",
        "score-too-low",
        "numeric-string",
        "label-string",
        "non-enum-fraction",
        "signed-factual",
        "signed-unclear",
        "unknown-basis",
        "neutral-explicit",
        "neutral-contextual",
        "null-explicit",
        "null-factual",
        "paraphrase",
        "quote-case-changed",
        "quote-spacing-changed",
    ],
)
def test_text_vote_rejects_invalid_rows(override):
    from experiments.block2.core import text_vote

    row = {
        "id": "turn-7",
        "text_score": 1,
        "basis": "explicit",
        "quote": "Спасибо, всё отлично!",
    }
    row.update(override)
    try:
        result = text_vote("turn-7", "Спасибо, всё отлично!", row)
    except (ValueError, TypeError):
        return
    assert result is None


@pytest.mark.parametrize("score", [-1, -0.5, 0.5, 1])
@pytest.mark.parametrize("basis", ["explicit", "contextual"])
@pytest.mark.parametrize("quote_state", ["empty", "absent"])
def test_text_vote_rejects_signed_score_without_quote(score, basis, quote_state):
    from experiments.block2.core import text_vote

    row = {"id": "turn-7", "text_score": score, "basis": basis}
    if quote_state == "empty":
        row["quote"] = ""
    try:
        result = text_vote("turn-7", "Спасибо, всё отлично! Я недоволен.", row)
    except (ValueError, TypeError):
        return
    assert result is None


@pytest.fixture
def operator_alone():
    """Operator speaks in channel 1; channel 2 is silent; mono is pure."""
    import numpy as np

    operator = np.array([0.2, -0.4, 0.6, -0.8, 0.4, -0.2], dtype=float)
    stereo = np.column_stack((operator, np.zeros_like(operator)))
    return stereo, operator[:, None]


@pytest.fixture
def customer_alone():
    """Customer speaks in channel 2; channel 1 is silent; mono is pure."""
    import numpy as np

    customer = np.array([-0.1, 0.3, -0.5, 0.7, -0.3, 0.1], dtype=float)
    stereo = np.column_stack((np.zeros_like(customer), customer))
    return stereo, customer[:, None]


@pytest.fixture
def disjoint_turns():
    """Different speakers alternate; mono loses the channel attribution."""
    import numpy as np

    operator = np.array([0.2, -0.4, 0.6, 0.0, 0.0, 0.0])
    customer = np.array([0.0, 0.0, 0.0, -0.7, 0.3, -0.1])
    return np.column_stack((operator, customer)), (operator + customer)[:, None]


@pytest.fixture
def overlapping_turns():
    """Both speakers are active in the same frames; mono mixes them."""
    import numpy as np

    operator = np.array([0.2, -0.4, 0.6, -0.8, 0.0, 0.0])
    customer = np.array([0.0, 0.0, -0.5, 0.7, -0.3, 0.1])
    return np.column_stack((operator, customer)), (operator + customer)[:, None]


@pytest.mark.parametrize("pair", ["operator_alone", "customer_alone", "disjoint_turns"])
@pytest.mark.parametrize(("role", "channel"), [("operator", 0), ("customer", 1)])
def test_stereo_routes_the_requested_channel(pair, role, channel, request):
    import numpy as np

    from experiments.block2.core import route_audio

    stereo, _ = request.getfixturevalue(pair)
    result = route_audio(stereo, role, mixed=False, overlap=False, attributed=True)
    assert isinstance(result, np.ndarray)
    assert result.ndim == 1
    np.testing.assert_array_equal(result, stereo[:, channel])


@pytest.mark.parametrize(
    ("pair", "role"), [("operator_alone", "operator"), ("customer_alone", "customer")]
)
def test_pure_attributed_mono_preserves_one_speaker(pair, role, request):
    import numpy as np

    from experiments.block2.core import route_audio

    _, mono = request.getfixturevalue(pair)
    result = route_audio(mono, role, mixed=False, overlap=False, attributed=True)
    assert isinstance(result, np.ndarray)
    assert result.ndim == 1
    np.testing.assert_array_equal(result, mono[:, 0])


@pytest.mark.parametrize("role", ["operator", "customer"])
def test_disjoint_mixed_mono_is_not_attributed_to_either_role(disjoint_turns, role):
    from experiments.block2.core import route_audio

    _, mono = disjoint_turns
    assert route_audio(mono, role, mixed=True, overlap=False, attributed=False) is None


@pytest.mark.parametrize("channels", [1, 2])
@pytest.mark.parametrize(("role", "channel"), [("operator", 0), ("customer", 1)])
def test_overlap_routes_separated_stereo_but_abstains_for_mono(
    overlapping_turns, channels, role, channel
):
    import numpy as np

    from experiments.block2.core import route_audio

    stereo, mono = overlapping_turns
    samples = mono if channels == 1 else stereo
    result = route_audio(
        samples, role, mixed=channels == 1, overlap=True, attributed=True
    )
    if channels == 1:
        assert result is None
    else:
        assert isinstance(result, np.ndarray)
        assert result.ndim == 1
        np.testing.assert_array_equal(result, stereo[:, channel])


@pytest.mark.parametrize("role", ["operator", "customer"])
def test_mono_overlap_abstains_even_when_not_marked_mixed(overlapping_turns, role):
    from experiments.block2.core import route_audio

    _, mono = overlapping_turns
    assert route_audio(mono, role, mixed=False, overlap=True, attributed=True) is None


@pytest.mark.parametrize("channels", [1, 2])
@pytest.mark.parametrize("role", [None, "unknown", "supervisor"])
def test_unknown_role_abstains(operator_alone, channels, role):
    from experiments.block2.core import route_audio

    stereo, mono = operator_alone
    samples = mono if channels == 1 else stereo
    assert (
        route_audio(samples, role, mixed=False, overlap=False, attributed=True) is None
    )


@pytest.mark.parametrize("role", ["operator", "customer"])
def test_unattributed_mono_is_ambiguous(operator_alone, role):
    from experiments.block2.core import route_audio

    _, mono = operator_alone
    assert route_audio(mono, role, mixed=False, overlap=False, attributed=False) is None


@pytest.mark.parametrize(
    ("pair", "role"), [("operator_alone", "operator"), ("customer_alone", "customer")]
)
def test_attributed_mixed_mono_routes_unambiguous_interval(pair, role, request):
    import numpy as np

    from experiments.block2.core import route_audio

    _, mono = request.getfixturevalue(pair)
    result = route_audio(mono, role, mixed=True, overlap=False, attributed=True)
    assert isinstance(result, np.ndarray)
    assert result.ndim == 1
    np.testing.assert_array_equal(result, mono[:, 0])


@pytest.mark.parametrize(
    ("pair", "overlap"), [("disjoint_turns", False), ("overlapping_turns", True)]
)
@pytest.mark.parametrize("role", ["operator", "customer"])
def test_duplicate_mixed_stereo_without_attribution_abstains(
    pair, overlap, role, request
):
    import numpy as np

    from experiments.block2.core import route_audio

    _, mono = request.getfixturevalue(pair)
    duplicated = np.repeat(mono, 2, axis=1)
    assert (
        route_audio(duplicated, role, mixed=True, overlap=overlap, attributed=False)
        is None
    )


@pytest.mark.parametrize(
    ("pair", "overlap"), [("disjoint_turns", False), ("overlapping_turns", True)]
)
@pytest.mark.parametrize("role", ["operator", "customer"])
def test_separated_stereo_without_attribution_abstains(pair, overlap, role, request):
    from experiments.block2.core import route_audio

    stereo, _ = request.getfixturevalue(pair)
    assert (
        route_audio(stereo, role, mixed=False, overlap=overlap, attributed=False)
        is None
    )
