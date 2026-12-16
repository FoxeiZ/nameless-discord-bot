from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = ["summarize_load_error", "summarize_playback_exception"]

_MAX_REASON_LENGTH: Final[int] = 160
_DEFAULT_PLAYBACK_ERROR: Final[str] = "Playback failed due to an upstream audio error."
_DEFAULT_LOAD_ERROR: Final[str] = "Unable to load tracks from the requested source."

_STACK_LINE_RE: Final[re.Pattern[str]] = re.compile(r"^\s*(?:at\s+|caused by:|\.{3}\s+\d+\s+more)", re.IGNORECASE)
_JAVA_PREFIX_RE: Final[re.Pattern[str]] = re.compile(r"^(?:[a-z_][\w$.]*\.)+[A-Z][\w$]*:\s*")
_VERSION_TAG_RE: Final[re.Pattern[str]] = re.compile(r"\(yts\.version:\s*[^)]+\)\s*", re.IGNORECASE)
_CLIENT_PREFIX_RE: Final[re.Pattern[str]] = re.compile(r"^Client\s+\[[^\]]+\]\s+failed:\s*", re.IGNORECASE)

_ERROR_RULES: Final[tuple[tuple[tuple[str, ...], str], ...]] = (
    (
        ("private video", "video is private", "members-only", "members only"),
        "This track is private or members-only and cannot be played.",
    ),
    (
        (
            "sign in to confirm",
            "confirm your age",
            "not a bot",
            "age verification",
            "age-restricted",
            "age restricted",
            "login required",
            "requires authentication",
            "oauth",
        ),
        "YouTube blocked playback for this track (login or age check required).",
    ),
    (
        ("not available in your country", "country restriction", "geo-restricted", "region-blocked"),
        "This track is unavailable in the server's region.",
    ),
    (
        (
            "this video is unavailable",
            "video is unavailable",
            "video unavailable",
            "no longer available",
            "removed by the uploader",
            "this video has been removed",
            "copyright",
        ),
        "This track is unavailable or has been removed.",
    ),
    (
        ("http error 403", "status code: 403", "403 forbidden", " 403", "(403)"),
        "Playback was rejected by the upstream source (HTTP 403).",
    ),
    (
        (
            "read timed out",
            "timed out",
            "eofexception",
            "connection reset",
            "unknownhostexception",
            "connectexception",
            "broken pipe",
        ),
        "The upstream audio stream timed out or dropped; try again or skip.",
    ),
    (
        ("allclientsfailedexception", "all clients failed", "no supported audio streams"),
        "No playable audio stream was returned for this track.",
    ),
)


def _match_rule(text: str) -> str | None:
    lowered = text.casefold()
    for hints, summary in _ERROR_RULES:
        if any(hint in lowered for hint in hints):
            return summary
    return None


def _strip_java_noise(raw: str) -> str:
    for line in raw.splitlines():
        if not line.strip() or _STACK_LINE_RE.match(line):
            continue
        cleaned = _CLIENT_PREFIX_RE.sub("", line.strip())
        # strip nested qualified class prefixes repeatedly for wrapped Java exceptions
        while True:
            next_cleaned = _JAVA_PREFIX_RE.sub("", cleaned)
            if next_cleaned == cleaned:
                break
            cleaned = next_cleaned
        cleaned = _VERSION_TAG_RE.sub("", cleaned).strip()
        if not cleaned or _STACK_LINE_RE.match(cleaned):
            continue
        collapsed = " ".join(cleaned.split())
        if len(collapsed) > _MAX_REASON_LENGTH:
            return f"{collapsed[: _MAX_REASON_LENGTH - 3].rstrip()}..."
        return collapsed
    return ""


def summarize_playback_exception(exception: Mapping[str, object]) -> tuple[str, bool]:
    message = str(exception.get("message") or "").strip()
    cause = str(exception.get("cause") or "").strip()
    should_disable = "403" in cause or "java.lang.RuntimeException" in cause

    combined = "\n".join(part for part in (message, cause) if part)
    if combined:
        matched = _match_rule(combined)
        if matched is not None:
            return matched, should_disable

    if message and not message.casefold().startswith("something went wrong"):
        cleaned_message = _strip_java_noise(message)
        if cleaned_message:
            return cleaned_message, should_disable

    cleaned_cause = _strip_java_noise(cause)
    if cleaned_cause:
        return cleaned_cause, should_disable

    return _DEFAULT_PLAYBACK_ERROR, should_disable


def summarize_load_error(raw: object) -> str:
    text = str(raw or "").strip()
    if not text:
        return _DEFAULT_LOAD_ERROR

    matched = _match_rule(text)
    if matched is not None:
        return matched

    cleaned = _strip_java_noise(text)
    return cleaned or _DEFAULT_LOAD_ERROR
