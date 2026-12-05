from __future__ import annotations

from typing import cast
from unittest.mock import AsyncMock

import pytest
from nameless.command.music_downloader.exceptions import NoConfidentMatchError
from nameless.command.music_downloader.links.convert import convert
from nameless.command.music_downloader.links.models import LinkMetadata
from nameless.command.music_downloader.ytdlp.client import YtDlpClient
from nameless.config import NamelessMusicDownloaderConfig


@pytest.mark.asyncio
async def test_convert_auto_selects_clear_winner() -> None:
    client = cast("YtDlpClient", AsyncMock(spec=YtDlpClient))

    # candidate 1 matches perfectly, candidate 2 is totally different
    client.extract = AsyncMock(
        return_value={
            "_type": "playlist",
            "entries": [
                {
                    "id": "match1",
                    "url": "https://www.youtube.com/watch?v=match1",
                    "title": "Blinding Lights",
                    "uploader": "The Weeknd",
                    "duration": 200,
                },
                {
                    "id": "match2",
                    "url": "https://www.youtube.com/watch?v=match2",
                    "title": "Random Other Song",
                    "uploader": "Someone Else",
                    "duration": 180,
                },
            ],
        }
    )

    metadata = LinkMetadata(
        title="Blinding Lights",
        artists=["The Weeknd"],
        duration_ms=200000,
        source="spotify",
    )

    result = await convert(metadata, client, NamelessMusicDownloaderConfig(), threshold=0.75, pick_margin=0.10)
    assert not result.requires_choice
    assert result.track is not None
    assert result.track.video_id == "match1"
    assert len(result.candidates) == 2
    assert result.candidates[0].score > 0.85


@pytest.mark.asyncio
async def test_convert_requires_picker_when_scores_are_within_margin() -> None:
    client = cast("YtDlpClient", AsyncMock(spec=YtDlpClient))

    # two candidates with nearly identical titles and matching artists
    client.extract = AsyncMock(
        return_value={
            "_type": "playlist",
            "entries": [
                {
                    "id": "cand1",
                    "url": "https://www.youtube.com/watch?v=cand1",
                    "title": "Blinding Lights (Official Video)",
                    "uploader": "The Weeknd",
                    "duration": 200,
                },
                {
                    "id": "cand2",
                    "url": "https://www.youtube.com/watch?v=cand2",
                    "title": "Blinding Lights (Official Audio)",
                    "uploader": "The Weeknd",
                    "duration": 200,
                },
            ],
        }
    )

    metadata = LinkMetadata(
        title="Blinding Lights",
        artists=["The Weeknd"],
        duration_ms=200000,
        source="spotify",
    )

    result = await convert(metadata, client, NamelessMusicDownloaderConfig(), threshold=0.75, pick_margin=0.10)
    assert result.requires_choice
    assert result.track is None
    assert len(result.candidates) == 2
    # both score high and close
    assert abs(result.candidates[0].score - result.candidates[1].score) < 0.10


@pytest.mark.asyncio
async def test_convert_rejects_when_all_below_threshold() -> None:
    client = cast("YtDlpClient", AsyncMock(spec=YtDlpClient))

    client.extract = AsyncMock(
        return_value={
            "_type": "playlist",
            "entries": [
                {
                    "id": "unrelated",
                    "url": "https://www.youtube.com/watch?v=unrelated",
                    "title": "Completely Unrelated Track",
                    "uploader": "Totally Unrelated Artist",
                    "duration": 500,
                }
            ],
        }
    )

    metadata = LinkMetadata(
        title="Blinding Lights",
        artists=["The Weeknd"],
        duration_ms=200000,
        source="spotify",
    )

    with pytest.raises(NoConfidentMatchError) as exc_info:
        await convert(metadata, client, NamelessMusicDownloaderConfig(), threshold=0.75)

    assert "below threshold" in str(exc_info.value)
    assert len(exc_info.value.candidates) == 1


@pytest.mark.asyncio
async def test_convert_rejects_empty_results() -> None:
    client = cast("YtDlpClient", AsyncMock(spec=YtDlpClient))

    client.extract = AsyncMock(
        return_value={
            "_type": "playlist",
            "entries": [],
        }
    )

    metadata = LinkMetadata(
        title="Some Song",
        artists=["Some Artist"],
        source="deezer",
    )

    with pytest.raises(NoConfidentMatchError):
        await convert(metadata, client, NamelessMusicDownloaderConfig())
