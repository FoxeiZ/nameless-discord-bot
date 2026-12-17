from __future__ import annotations

from typing import Any

import pytest
from nameless.command.music_downloader.exceptions import NoTracksFoundError
from nameless.command.music_downloader.ytdlp.search import resolve, search


class StubClient:
    def __init__(self, info: dict[str, Any]) -> None:
        self.info = info
        self.calls: list[dict[str, Any]] = []

    async def extract(
        self,
        url: str,
        *,
        flat: bool,
        noplaylist: bool,
        playlist_limit: int | None = None,
    ) -> dict[str, Any]:
        self.calls.append({"url": url, "flat": flat, "noplaylist": noplaylist, "playlist_limit": playlist_limit})
        return self.info


def _video(video_id: str, title: str) -> dict[str, Any]:
    return {
        "id": video_id,
        "title": title,
        "duration": 200,
        "uploader": "Artist - Topic",
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "webpage_url": None,
        "thumbnail": None,
        "is_live": None,
    }


@pytest.mark.anyio
async def test_search_builds_flat_ytsearch_query() -> None:
    client = StubClient({"entries": [_video("a", "One")]})

    tracks = await search(client, "  some song  ", 5)  # type: ignore[arg-type]

    assert [track.video_id for track in tracks] == ["a"]
    assert client.calls == [{"url": "ytsearch5:some song", "flat": True, "noplaylist": True, "playlist_limit": None}]


@pytest.mark.anyio
async def test_search_caps_limit_at_one() -> None:
    client = StubClient({"entries": [_video("a", "One")]})

    await search(client, "song", 0)  # type: ignore[arg-type]

    assert client.calls[0]["url"] == "ytsearch1:song"


@pytest.mark.anyio
async def test_search_rejects_empty_query_without_calling_ytdlp() -> None:
    client = StubClient({"entries": []})

    with pytest.raises(NoTracksFoundError):
        await search(client, "   ", 5)  # type: ignore[arg-type]

    assert client.calls == []


@pytest.mark.anyio
async def test_search_raises_when_no_results() -> None:
    client = StubClient({"entries": []})

    with pytest.raises(NoTracksFoundError):
        await search(client, "song", 5)  # type: ignore[arg-type]


@pytest.mark.anyio
async def test_resolve_single_video() -> None:
    client = StubClient({"_type": "video", **_video("a", "One")})

    collection = await resolve(client, "https://www.youtube.com/watch?v=a", max_items=10)  # type: ignore[arg-type]

    assert collection.title == "One"
    assert collection.is_playlist is False
    assert [track.video_id for track in collection.tracks] == ["a"]
    assert client.calls[0]["playlist_limit"] == 10
    assert client.calls[0]["noplaylist"] is False


@pytest.mark.anyio
async def test_resolve_playlist_caps_entries() -> None:
    client = StubClient(
        {
            "_type": "playlist",
            "title": "My Playlist",
            "entries": [_video("a", "One"), _video("b", "Two"), _video("c", "Three")],
        }
    )

    collection = await resolve(client, "https://www.youtube.com/playlist?list=x", max_items=2)  # type: ignore[arg-type]

    assert collection.title == "My Playlist"
    assert collection.is_playlist is True
    assert [track.video_id for track in collection.tracks] == ["a", "b"]


@pytest.mark.anyio
async def test_resolve_skips_null_entries() -> None:
    client = StubClient({"_type": "playlist", "title": "Mixed", "entries": [None, _video("a", "One")]})

    collection = await resolve(client, "https://www.youtube.com/playlist?list=x", max_items=10)  # type: ignore[arg-type]

    assert [track.video_id for track in collection.tracks] == ["a"]


@pytest.mark.anyio
async def test_resolve_raises_when_empty() -> None:
    client = StubClient({"_type": "playlist", "title": "Empty", "entries": []})

    with pytest.raises(NoTracksFoundError):
        await resolve(client, "https://www.youtube.com/playlist?list=x", max_items=10)  # type: ignore[arg-type]
