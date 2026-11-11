from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    Romanizer = Callable[[str], str]

__all__ = ["MatchResult", "TrackMatcher", "clean_album_name"]

# scores are load bearing for link conversion; do not retune without re-running
# the matcher regression table in tests/test_metadata_matcher.py
_MIN_TITLE_SCORE: Final[float] = 0.60
_DURATION_FULL_CREDIT_SECONDS: Final[float] = 4.0
_DURATION_REJECT_SECONDS: Final[float] = 30.0
_DEFAULT_THRESHOLD: Final[float] = 0.75

_NOISE_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(
        r"\[\s*(?:official\s+)?(?:music\s+)?(?:video|audio|mv|visualizer|lyric\s+video|audio\s+video|4k|hd|remastered)\s*\]",
        re.IGNORECASE,
    ),
    re.compile(
        r"\(\s*(?:official\s+)?(?:music\s+)?(?:video|audio|mv|visualizer|lyric\s+video|audio\s+video|4k|hd|remastered)\s*\)",
        re.IGNORECASE,
    ),
    re.compile(
        r"【\s*(?:official\s+)?(?:music\s+)?(?:video|audio|mv|visualizer|lyric\s+video|オリジナル楽曲|オリジナル曲|オリジナル|歌ってみた)\s*】",
        re.IGNORECASE,
    ),
    re.compile(r"\[\s*(?:tv\s*size|short\s*ver\.?|full\s*ver\.?|cover)\s*\]", re.IGNORECASE),
    re.compile(r"\(\s*(?:tv\s*size|short\s*ver\.?|full\s*ver\.?|cover)\s*\)", re.IGNORECASE),
)
_FEAT_PATTERN: Final[re.Pattern[str]] = re.compile(r"\s*([(\[])(?:feat|ft)\.?\s+[^)\]]+([)\]])", re.IGNORECASE)
_JP_QUOTES_PATTERN: Final[re.Pattern[str]] = re.compile(r"[「『]([^」』]+)[」』]")
_TITLE_SEPARATOR_PATTERN: Final[re.Pattern[str]] = re.compile(r"\s*[-–—|/]\s*")
_WHITESPACE_PATTERN: Final[re.Pattern[str]] = re.compile(r"\s+")
_WORD_PATTERN: Final[re.Pattern[str]] = re.compile(r"\w+")

# suffix-anchored so real names such as "Singles Collection" and
# "Album of the Year" survive; a bare "Single" is kept because stripping it
# would leave an empty tag
_ALBUM_SUFFIX_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:\s*[-–—:]\s*|\s+)\b(?:single|album|ep)\b\s*$",
    re.IGNORECASE,
)

_ARTIST_DELIMS: Final[tuple[str, ...]] = (
    " & ",
    " feat. ",
    " feat ",
    " ft. ",
    " ft ",
    " x ",
    " × ",
    " + ",
    " with ",
    " and ",
    ", ",
)


def _identity(text: str) -> str:
    return text


@dataclass(eq=False, repr=False, slots=True)
class MatchResult:
    """Outcome of scoring one candidate against an expected track."""

    passed: bool
    score: float
    artist_score: float
    title_score: float
    duration_score: float


class TrackMatcher:
    """Title, artist and duration scoring used to validate search candidates.

    The optional `romanizer` folds scripts such as Japanese into Latin text. It
    defaults to the identity function, so the matcher has no third-party
    dependency and no import side effect.
    """

    def __init__(self, romanizer: Romanizer | None = None) -> None:
        self._romanize: Romanizer = romanizer or _identity

    def clean_title(self, title: str, expected_artist: str = "") -> str:
        """Strip release noise and fold `Artist - Title` using the artist hint."""

        cleaned = title
        for pattern in _NOISE_PATTERNS:
            cleaned = pattern.sub("", cleaned)
        cleaned = _FEAT_PATTERN.sub("", cleaned)

        quote = _JP_QUOTES_PATTERN.search(cleaned)
        if quote:
            quote_content = quote.group(1).strip()
            remainder = _JP_QUOTES_PATTERN.sub("", cleaned).strip()
            if (expected_artist and self.score_artist(expected_artist, remainder) >= 0.7) or (
                len(quote_content) >= 2 and len(remainder) <= len(quote_content)
            ):
                cleaned = quote_content

        parts = _TITLE_SEPARATOR_PATTERN.split(cleaned, maxsplit=1)
        if len(parts) == 2:
            left, right = parts[0].strip(), parts[1].strip()
            if expected_artist:
                if self.score_artist(expected_artist, left) >= 0.7:
                    cleaned = right
                elif self.score_artist(expected_artist, right) >= 0.7:
                    cleaned = left

        cleaned = _WHITESPACE_PATTERN.sub(" ", cleaned).strip(" -_–—|/\"'")
        return cleaned or title

    @staticmethod
    def _split_artists(artist_str: str) -> list[str]:
        normalized = artist_str
        for delimiter in _ARTIST_DELIMS:
            normalized = normalized.replace(delimiter, ", ")
        return [artist.strip() for artist in normalized.split(",") if artist.strip()]

    def score_artist(self, expected: str, candidate: str, extra_hints: Sequence[str] | None = None) -> float:
        if not expected or not candidate:
            return 0.0

        expected_clean = expected.strip().lower()
        candidate_clean = candidate.strip().lower()
        if expected_clean == candidate_clean:
            return 1.0

        expected_romaji = self._romanize(expected).strip().lower()
        candidate_romaji = self._romanize(candidate).strip().lower()
        if expected_romaji in (candidate_romaji, candidate_clean) or expected_clean == candidate_romaji:
            return 0.95

        ratio = SequenceMatcher(lambda char: char in ("-", "_", " ", "."), expected_clean, candidate_clean).ratio()
        if ratio >= 0.90:
            return 0.90

        expected_tokens = set(_WORD_PATTERN.findall(expected_romaji))
        candidate_tokens = set(_WORD_PATTERN.findall(candidate_romaji))
        common = expected_tokens & candidate_tokens
        if common and any(len(token) >= 3 for token in common):
            return 0.85

        for hint in extra_hints or ():
            if not hint:
                continue
            hint_clean = hint.strip().lower()
            hint_romaji = self._romanize(hint).strip().lower()
            if candidate_clean in hint_clean or candidate_romaji in hint_romaji:
                return 0.85

        expected_list = self._split_artists(expected)
        candidate_list = self._split_artists(candidate)
        if not expected_list or not candidate_list:
            return 0.0

        primary_expected = expected_list[0].lower()
        primary_candidate = candidate_list[0].lower()
        primary_expected_romaji = self._romanize(expected_list[0]).lower()
        primary_candidate_romaji = self._romanize(candidate_list[0]).lower()

        if primary_expected in (primary_candidate, primary_candidate_romaji) or primary_expected_romaji in (
            primary_candidate_romaji,
            primary_candidate,
        ):
            return 1.0 if len(expected_list) == len(candidate_list) else 0.90

        if (
            SequenceMatcher(None, primary_expected, primary_candidate).ratio() >= 0.85
            or SequenceMatcher(None, primary_expected_romaji, primary_candidate_romaji).ratio() >= 0.85
        ):
            return 0.90

        max_overlap = 0.0
        for expected_artist in expected_list:
            expected_low = expected_artist.lower()
            expected_romaji_artist = self._romanize(expected_artist).lower()
            for candidate_artist in candidate_list:
                candidate_low = candidate_artist.lower()
                candidate_romaji_artist = self._romanize(candidate_artist).lower()
                if expected_low in (candidate_low, candidate_romaji_artist) or expected_romaji_artist in (
                    candidate_romaji_artist,
                    candidate_low,
                ):
                    max_overlap = max(max_overlap, 0.85)
                elif SequenceMatcher(None, expected_low, candidate_low).ratio() >= 0.85:
                    max_overlap = max(max_overlap, 0.75)
                elif (
                    len(expected_low) >= 3
                    and len(candidate_low) >= 3
                    and (expected_low in candidate_low or candidate_low in expected_low)
                ):
                    max_overlap = max(max_overlap, 0.70)

        return max_overlap

    def score_title(
        self,
        expected: str,
        candidate: str,
        tags: Sequence[str] | None = None,
        expected_artist: str = "",
    ) -> float:
        if not expected or not candidate:
            return 0.0

        clean_expected = self.clean_title(expected, expected_artist)
        clean_candidate = self.clean_title(candidate)

        def compare(first: str, second: str) -> float:
            if not first or not second:
                return 0.0
            first_low = first.strip().lower()
            second_low = second.strip().lower()
            if first_low == second_low:
                return 1.0
            first_romaji = self._romanize(first).strip().lower()
            second_romaji = self._romanize(second).strip().lower()
            if first_romaji in (second_romaji, second_low) or first_low == second_romaji:
                return 0.98
            ratio = max(
                SequenceMatcher(lambda char: char in ("-", "_", " ", "'", '"'), first_low, second_low).ratio(),
                SequenceMatcher(lambda char: char in ("-", "_", " ", "'", '"'), first_romaji, second_romaji).ratio(),
            )
            if len(first_low) >= 4 and len(second_low) >= 4:
                if first_low in second_low or second_low in first_low:
                    ratio = max(ratio, 0.85)
                if first_romaji in second_romaji or second_romaji in first_romaji:
                    ratio = max(ratio, 0.85)
            return ratio

        best = max(
            compare(expected, candidate),
            compare(clean_expected, clean_candidate),
            compare(clean_expected, candidate),
            compare(expected, clean_candidate),
        )
        for tag in tags or ():
            best = max(best, compare(tag, candidate), compare(tag, clean_candidate))

        return round(best, 3)

    @staticmethod
    def score_duration(expected_sec: float | None, candidate_sec: float | None) -> tuple[bool, float]:
        if expected_sec is None or candidate_sec is None or expected_sec <= 0 or candidate_sec <= 0:
            return True, 1.0

        difference = abs(expected_sec - candidate_sec)
        if difference <= _DURATION_FULL_CREDIT_SECONDS:
            return True, 1.0
        if difference > _DURATION_REJECT_SECONDS:
            return False, 0.0

        penalty = ((difference - _DURATION_FULL_CREDIT_SECONDS) / 26.0) * 0.8
        return True, round(max(0.2, 1.0 - penalty), 3)

    def evaluate_candidate(
        self,
        expected_title: str,
        expected_artist: str,
        expected_duration: float | None,
        candidate_title: str,
        candidate_artist: str,
        candidate_duration: float | None,
        tags: Sequence[str] | None = None,
        extra_artist_hints: Sequence[str] | None = None,
        threshold: float = _DEFAULT_THRESHOLD,
    ) -> MatchResult:
        artist_score = self.score_artist(expected_artist, candidate_artist, extra_hints=extra_artist_hints)
        if artist_score <= 0.0:
            return MatchResult(False, 0.0, artist_score, 0.0, 0.0)

        title_score = self.score_title(
            expected_title,
            candidate_title,
            tags=tags,
            expected_artist=expected_artist,
        )
        if title_score < _MIN_TITLE_SCORE:
            return MatchResult(False, 0.0, artist_score, title_score, 0.0)

        duration_passed, duration_score = self.score_duration(expected_duration, candidate_duration)
        if not duration_passed:
            return MatchResult(False, 0.0, artist_score, title_score, 0.0)

        if (
            expected_duration is not None
            and candidate_duration is not None
            and expected_duration > 0
            and candidate_duration > 0
        ):
            composite = 0.50 * title_score + 0.35 * artist_score + 0.15 * duration_score
        else:
            composite = 0.60 * title_score + 0.40 * artist_score

        rounded = round(composite, 3)
        return MatchResult(rounded >= threshold, rounded, artist_score, title_score, duration_score)


def clean_album_name(album_name: str) -> str:
    """Drop a trailing release-type word without corrupting the real title."""

    stripped = album_name.strip()
    if not stripped:
        return ""
    cleaned = _ALBUM_SUFFIX_PATTERN.sub("", stripped).strip()
    return cleaned or stripped
