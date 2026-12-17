from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from nameless.command.music_downloader.metadata.innertube import (
    InnerTubeClient,
    find_album_browse_id,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from nameless.command.music_downloader.metadata.innertube import JsonObject


def _next_payload(browse_id: str = "MPREb_test") -> JsonObject:
    return {
        "contents": {
            "singleColumn": [
                {"browseEndpoint": {"browseId": "UC_artist"}},
                {"longByline": {"runs": [{"navigationEndpoint": {"browseEndpoint": {"browseId": browse_id}}}]}},
            ]
        }
    }


def _client(
    handler: Callable[[httpx.Request], httpx.Response],
    **kwargs: Any,
) -> tuple[httpx.AsyncClient, InnerTubeClient]:
    session = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return session, InnerTubeClient(session, **kwargs)


def test_find_album_browse_id_returns_the_first_album_id() -> None:
    assert find_album_browse_id(_next_payload("MPREb_GLAurtvVWZm")) == "MPREb_GLAurtvVWZm"


def test_find_album_browse_id_returns_none_when_absent() -> None:
    payload: JsonObject = {"contents": {"items": [{"browseEndpoint": {"browseId": "UC_artist"}}]}}

    assert find_album_browse_id(payload) is None


@pytest.mark.parametrize("payload", [{}, {"a": [None, 1, "x"]}, {"a": {"b": [{"c": 1}]}}])
def test_find_album_browse_id_tolerates_odd_payloads(payload: JsonObject) -> None:
    assert find_album_browse_id(payload) is None


@pytest.mark.anyio
async def test_fetch_next_posts_the_video_id() -> None:
    seen: list[JsonObject] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"contents": {}})

    session, client = _client(handler)
    async with session:
        result = await client.fetch_next("abc123")

    assert result == {"contents": {}}
    assert seen[0]["videoId"] == "abc123"
    assert "context" in seen[0]


@pytest.mark.anyio
async def test_fetch_browse_posts_the_browse_id() -> None:
    seen: list[JsonObject] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"contents": {}})

    session, client = _client(handler)
    async with session:
        await client.fetch_browse("MPREb_test")

    assert seen[0]["browseId"] == "MPREb_test"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, json=["not", "an", "object"]),
        httpx.Response(200, text="not json"),
        httpx.Response(500, text="boom"),
    ],
)
async def test_fetch_returns_none_on_failure(response: httpx.Response) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return response

    session, client = _client(handler)
    async with session:
        assert await client.fetch_next("abc123") is None


@pytest.mark.anyio
async def test_responses_are_cached_per_instance() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"contents": {"n": calls}})

    session, client = _client(handler)
    async with session:
        first = await client.fetch_next("abc123")
        second = await client.fetch_next("abc123")

    assert calls == 1
    assert first is second


@pytest.mark.anyio
async def test_cache_is_bounded() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"contents": {"n": calls}})

    session, client = _client(handler, cache_size=1)
    async with session:
        await client.fetch_next("a")
        await client.fetch_next("b")
        await client.fetch_next("a")

    assert calls == 3


@pytest.mark.anyio
async def test_zero_cache_size_disables_caching() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"contents": {}})

    session, client = _client(handler, cache_size=0)
    async with session:
        await client.fetch_next("a")
        await client.fetch_next("a")

    assert calls == 2
