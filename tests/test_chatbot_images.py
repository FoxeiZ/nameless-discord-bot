from __future__ import annotations

import base64
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from nameless.command.chatbot.images import ImageFetcher
from nameless.config import NamelessChatbotConfig, NamelessChatbotVisionConfig

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"fake-image-body"


def _response(content: bytes, content_type: str, status: int = 200) -> MagicMock:
    resp = MagicMock()
    resp.content = content
    resp.headers = {"content-type": content_type}
    resp.status_code = status
    if status >= 400:
        resp.raise_for_status.side_effect = httpx.HTTPStatusError("err", request=MagicMock(), response=resp)
    else:
        resp.raise_for_status = MagicMock()
    return resp


def _fetcher_with(response: MagicMock) -> tuple[ImageFetcher, MagicMock]:
    """A fetcher whose httpx client is a mock returning ``response``."""
    client = MagicMock()
    client.get = AsyncMock(return_value=response)
    client.aclose = AsyncMock()
    fetcher = ImageFetcher(NamelessChatbotConfig())
    fetcher._client = client
    return fetcher, client


@pytest.mark.asyncio
async def test_image_fetcher_encodes_image_as_data_uri():
    fetcher, _ = _fetcher_with(_response(PNG_BYTES, "image/png"))
    uri = await fetcher.fetch("https://cdn.example/a.png")

    assert uri is not None
    assert uri.startswith("data:image/png;base64,")
    assert base64.b64decode(uri.split(",", 1)[1]) == PNG_BYTES
    await fetcher.close()


@pytest.mark.asyncio
async def test_image_fetcher_rejects_non_image_content_type():
    fetcher, _ = _fetcher_with(_response(b"<html>", "text/html"))
    uri = await fetcher.fetch("https://news.example/article")

    assert uri is None
    await fetcher.close()


@pytest.mark.asyncio
async def test_image_fetcher_rejects_oversized_image():
    fetcher = ImageFetcher(NamelessChatbotConfig(vision=NamelessChatbotVisionConfig(image_max_bytes=4)))
    client = MagicMock()
    client.get = AsyncMock(return_value=_response(PNG_BYTES, "image/png"))
    client.aclose = AsyncMock()
    fetcher._client = client

    uri = await fetcher.fetch("https://cdn.example/huge.png")

    assert uri is None
    await fetcher.close()


@pytest.mark.asyncio
async def test_image_fetcher_returns_none_on_http_error():
    fetcher, _ = _fetcher_with(_response(b"", "image/png", status=404))
    uri = await fetcher.fetch("https://cdn.example/missing.png")

    assert uri is None
    await fetcher.close()


@pytest.mark.asyncio
async def test_image_fetcher_reports_cached_size():
    """The preview asks for payload size; it must not trigger a download."""
    fetcher, client = _fetcher_with(_response(PNG_BYTES, "image/png"))

    assert fetcher.cached_size("https://cdn.example/a.png") is None

    uri = await fetcher.fetch("https://cdn.example/a.png")

    assert uri is not None
    assert fetcher.cached_size("https://cdn.example/a.png") == len(uri)
    client.get.assert_awaited_once()
    await fetcher.close()


@pytest.mark.asyncio
async def test_image_fetcher_caches_by_url():
    fetcher, client = _fetcher_with(_response(PNG_BYTES, "image/png"))
    first = await fetcher.fetch("https://cdn.example/a.png")
    second = await fetcher.fetch("https://cdn.example/a.png")

    assert first == second
    client.get.assert_awaited_once()
    await fetcher.close()


@pytest.mark.asyncio
async def test_image_fetcher_caches_failures():
    """A dead URL is not re-downloaded on every turn while it stays buffered."""
    fetcher, client = _fetcher_with(_response(b"", "image/png", status=404))

    first = await fetcher.fetch("https://cdn.example/missing.png")
    second = await fetcher.fetch("https://cdn.example/missing.png")

    assert first is None
    assert second is None
    client.get.assert_awaited_once()
    await fetcher.close()


@pytest.mark.asyncio
async def test_image_fetcher_caches_non_image_failures():
    fetcher, client = _fetcher_with(_response(b"<html>", "text/html"))

    assert await fetcher.fetch("https://news.example/article") is None
    assert await fetcher.fetch("https://news.example/article") is None
    client.get.assert_awaited_once()
    await fetcher.close()
