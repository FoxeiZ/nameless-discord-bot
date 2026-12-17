from __future__ import annotations

import pytest
from nameless.command.music_downloader.metadata.matcher import MatchResult, TrackMatcher, clean_album_name


def test_clean_title_unwraps_japanese_quotes_when_the_rest_is_the_artist() -> None:
    matcher = TrackMatcher()

    assert matcher.clean_title("【MV】YOASOBI「夜に駆ける」", "YOASOBI") == "夜に駆ける"


def test_clean_title_folds_artist_title_without_eating_a_second_separator() -> None:
    matcher = TrackMatcher()

    assert matcher.clean_title("Aimer - 残響散歌 / THE FIRST TAKE", "Aimer") == "残響散歌 / THE FIRST TAKE"


def test_clean_title_returns_original_when_everything_is_stripped() -> None:
    matcher = TrackMatcher()

    assert matcher.clean_title("(Official Video)") == "(Official Video)"


def test_score_artist_is_one_for_an_exact_match() -> None:
    assert TrackMatcher().score_artist("The Weeknd", "The Weeknd") == 1.0


def test_score_artist_is_case_insensitive() -> None:
    assert TrackMatcher().score_artist("The Weeknd", "the weeknd") == 1.0


def test_score_artist_uses_the_injected_romanizer() -> None:
    mapping = {"ヨルシカ": "yorushika"}
    matcher = TrackMatcher(romanizer=lambda text: mapping.get(text, text))

    assert matcher.score_artist("ヨルシカ", "yorushika") == 0.95


def test_score_artist_without_a_romanizer_does_not_fold_scripts() -> None:
    assert TrackMatcher().score_artist("ヨルシカ", "yorushika") == 0.0


def test_score_artist_uses_extra_hints() -> None:
    hints = ["PSYQUI - Hysteric night girl"]

    assert TrackMatcher().score_artist("Hysteric night girl", "PSYQUI", extra_hints=hints) >= 0.85


@pytest.mark.parametrize(
    ("difference", "expected_pass", "minimum", "maximum"),
    [
        (0.0, True, 1.0, 1.0),
        (3.0, True, 1.0, 1.0),
        (4.0, True, 1.0, 1.0),
        (10.0, True, 0.2, 0.9),
        (30.0, True, 0.2, 0.9),
        (31.0, False, 0.0, 0.0),
        (40.0, False, 0.0, 0.0),
    ],
)
def test_score_duration_boundaries(difference: float, expected_pass: bool, minimum: float, maximum: float) -> None:
    passed, score = TrackMatcher().score_duration(200.0, 200.0 + difference)

    assert passed is expected_pass
    assert minimum <= score <= maximum


def test_score_duration_without_both_values_is_neutral() -> None:
    assert TrackMatcher().score_duration(None, 200.0) == (True, 1.0)
    assert TrackMatcher().score_duration(200.0, None) == (True, 1.0)


def test_evaluate_candidate_accepts_an_exact_match() -> None:
    result = TrackMatcher().evaluate_candidate(
        "Blinding Lights",
        "The Weeknd",
        200.0,
        "Blinding Lights (Official Audio)",
        "The Weeknd",
        203.0,
    )

    assert result.passed is True
    assert result.score == 1.0
    assert result.artist_score == 1.0
    assert result.title_score > 0.9
    assert result.duration_score == 1.0


def test_evaluate_candidate_rejects_a_mismatched_artist() -> None:
    result = TrackMatcher().evaluate_candidate(
        "Blinding Lights",
        "The Weeknd",
        200.0,
        "Blinding Lights",
        "Drake",
        200.0,
    )

    assert result.passed is False
    assert result.score == 0.0
    assert result.artist_score == 0.0


def test_evaluate_candidate_rejects_a_far_duration() -> None:
    result = TrackMatcher().evaluate_candidate(
        "Blinding Lights",
        "The Weeknd",
        200.0,
        "Blinding Lights",
        "The Weeknd",
        240.0,
    )

    assert result.passed is False
    assert result.score == 0.0
    assert result.duration_score == 0.0


def test_evaluate_candidate_rejects_a_remix_against_the_original() -> None:
    result = TrackMatcher().evaluate_candidate(
        "Blinding Lights",
        "The Weeknd",
        200.0,
        "Blinding Lights (Hardstyle Remix)",
        "Some DJ",
        200.0,
    )

    assert result.passed is False


def test_evaluate_candidate_honours_a_custom_threshold() -> None:
    result = TrackMatcher().evaluate_candidate(
        "Blinding Lights",
        "The Weeknd",
        200.0,
        "Blinding Lights",
        "The Weeknd",
        200.0,
        threshold=1.01,
    )

    assert isinstance(result, MatchResult)
    assert result.passed is False
    assert result.score == 1.0


def test_clean_album_name_regression_table() -> None:
    # case 1 in each tuple is the value the source script produced and must not
    # be reproduced; the expected value is what the tag should contain
    cases = {
        "Singles Collection": "Singles Collection",
        "Album of the Year": "Album of the Year",
        "The Album": "The",
        "Single": "Single",
        "Kakeashi": "Kakeashi",
        "Kakeashi - Single": "Kakeashi",
        "": "",
    }

    for source, expected in cases.items():
        assert clean_album_name(source) == expected, source
