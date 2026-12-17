from __future__ import annotations

import pytest
from nameless.command.music_downloader.exceptions import (
    AuthRequiredError,
    DownloadCommandError,
    NoConfidentMatchError,
    NoTracksFoundError,
    TrackPrivateError,
    TrackUnavailableError,
    UnsupportedUrlError,
)
from nameless.command.music_downloader.ytdlp.errors import translate_download_error


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("ERROR: Unsupported URL: https://example.com/x", UnsupportedUrlError),
        ("No suitable request handler found", UnsupportedUrlError),
        ("ERROR: Private video. Sign in if you've been granted access", TrackPrivateError),
        ("ERROR: Sign in to confirm you're not a bot", AuthRequiredError),
        ("ERROR: This video requires age verification", AuthRequiredError),
        ("ERROR: HTTP Error 404: Not Found", TrackUnavailableError),
        ("ERROR: Video unavailable", TrackUnavailableError),
        ("ERROR: This video has been removed by the uploader", TrackUnavailableError),
    ],
)
def test_translate_download_error_maps_known_messages(message: str, expected: type[DownloadCommandError]) -> None:
    translated = translate_download_error(RuntimeError(message))

    assert type(translated) is expected
    assert str(translated)


def test_translate_download_error_is_case_insensitive() -> None:
    translated = translate_download_error(RuntimeError("error: PRIVATE VIDEO"))

    assert isinstance(translated, TrackPrivateError)


def test_translate_download_error_surfaces_404_message() -> None:
    translated = translate_download_error(RuntimeError("ERROR: HTTP Error 404: Not Found"))

    assert str(translated) == "That link returned 404."


def test_translate_download_error_falls_back_to_generic() -> None:
    translated = translate_download_error(RuntimeError("something none of the rules know about"))

    assert type(translated) is DownloadCommandError
    assert str(translated) == DownloadCommandError.default_message


def test_exception_vocabulary_shares_one_base_class() -> None:
    for exc_type in (
        UnsupportedUrlError,
        TrackUnavailableError,
        TrackPrivateError,
        AuthRequiredError,
        NoTracksFoundError,
    ):
        assert issubclass(exc_type, DownloadCommandError)

    assert issubclass(NoConfidentMatchError, DownloadCommandError)
