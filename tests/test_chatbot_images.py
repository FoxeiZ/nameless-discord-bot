from __future__ import annotations

import base64
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from nameless.command.chatbot.images import (
    ImageFetcher,
    is_discord_attachment_expired,
    is_discord_attachment_url,
)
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


def test_is_discord_attachment_url():
    assert is_discord_attachment_url("https://cdn.discordapp.com/attachments/123/456/image.png")
    assert is_discord_attachment_url("https://media.discordapp.net/attachments/123/456/image.png")
    assert not is_discord_attachment_url("https://cdn.discordapp.com/emojis/123.png")
    assert not is_discord_attachment_url("https://cdn.example.com/attachments/123/456/image.png")
    assert not is_discord_attachment_url("invalid-url")


def test_is_discord_attachment_expired():
    expired_url = "https://cdn.discordapp.com/attachments/123/456/image.png?ex=6afc42d4&is=6afaf154"
    fresh_url = "https://cdn.discordapp.com/attachments/123/456/image.png?ex=7fffffff"
    no_ex_url = "https://cdn.discordapp.com/attachments/123/456/image.png"
    malformed_url = "https://cdn.discordapp.com/attachments/123/456/image.png?ex=nothex"

    # ex=6afc42d4 is 1794917076
    assert is_discord_attachment_expired(expired_url, current_time=1794917077.0)
    assert is_discord_attachment_expired(expired_url, current_time=1794917050.0, buffer_seconds=60.0)
    assert not is_discord_attachment_expired(fresh_url, current_time=1000.0)
    assert not is_discord_attachment_expired(no_ex_url, current_time=2000000000.0)
    assert not is_discord_attachment_expired(malformed_url, current_time=2000000000.0)


@pytest.mark.asyncio
async def test_image_fetcher_preemptively_refreshes_expired_discord_attachment():
    expired_url = "https://cdn.discordapp.com/attachments/123/456/pic.png?ex=6afc42d4"
    refreshed_url = "https://cdn.discordapp.com/attachments/123/456/pic.png?ex=7fffffff"

    refresher = AsyncMock(return_value=refreshed_url)
    fetcher = ImageFetcher(NamelessChatbotConfig(), url_refresher=refresher)

    client = MagicMock()
    client.get = AsyncMock(return_value=_response(PNG_BYTES, "image/png"))
    client.aclose = AsyncMock()
    fetcher._client = client

    uri = await fetcher.fetch(expired_url)

    assert uri is not None
    assert uri.startswith("data:image/png;base64,")
    refresher.assert_awaited_once_with(expired_url)
    client.get.assert_awaited_once_with(refreshed_url)

    # cached under both original and refreshed URL keys
    assert fetcher.cached_size(expired_url) == len(uri)
    assert fetcher.cached_size(refreshed_url) == len(uri)
    await fetcher.close()


@pytest.mark.asyncio
async def test_image_fetcher_fallback_refresh_on_404_download():
    # URL marked fresh by timestamp, but Discord CDN yields 404 (e.g. revoked or skewed)
    fresh_url = "https://cdn.discordapp.com/attachments/123/456/pic.png?ex=7fffffff"
    refreshed_url = "https://cdn.discordapp.com/attachments/123/456/pic.png?ex=7fffffff_new"

    refresher = AsyncMock(return_value=refreshed_url)
    fetcher = ImageFetcher(NamelessChatbotConfig(), url_refresher=refresher)

    resp_404 = _response(b"", "image/png", status=404)
    resp_200 = _response(PNG_BYTES, "image/png", status=200)

    client = MagicMock()
    client.get = AsyncMock(side_effect=[resp_404, resp_200])
    client.aclose = AsyncMock()
    fetcher._client = client

    uri = await fetcher.fetch(fresh_url)

    assert uri is not None
    assert uri.startswith("data:image/png;base64,")
    refresher.assert_awaited_once_with(fresh_url)
    assert client.get.await_count == 2
    assert fetcher.cached_size(fresh_url) == len(uri)
    await fetcher.close()


@pytest.mark.asyncio
async def test_image_fetcher_records_failure_if_refresher_fails():
    expired_url = "https://cdn.discordapp.com/attachments/123/456/pic.png?ex=6afc42d4"

    refresher = AsyncMock(return_value=None)
    fetcher = ImageFetcher(NamelessChatbotConfig(), url_refresher=refresher)

    client = MagicMock()
    client.get = AsyncMock(return_value=_response(b"", "image/png", status=404))
    client.aclose = AsyncMock()
    fetcher._client = client

    uri = await fetcher.fetch(expired_url)

    assert uri is None
    refresher.assert_awaited_once_with(expired_url)
    assert expired_url in fetcher._failures
    await fetcher.close()


@pytest.mark.parametrize("mime_type", ["image/gif", "image/svg+xml", "image/heic"])
@pytest.mark.asyncio
async def test_image_fetcher_rejects_unsupported_image_mime_types(mime_type: str):
    fetcher, _ = _fetcher_with(_response(b"GIF89a", mime_type))
    uri = await fetcher.fetch("https://cdn.example/anim.gif")

    assert uri is None
    await fetcher.close()


@pytest.mark.parametrize(
    ("raw_mime", "expected_prefix"),
    [
        ("image/jpeg", "data:image/jpeg;base64,"),
        ("image/jpg", "data:image/jpeg;base64,"),
        ("image/webp; charset=binary", "data:image/webp;base64,"),
    ],
)
@pytest.mark.asyncio
async def test_image_fetcher_accepts_and_normalizes_supported_mime_types(raw_mime: str, expected_prefix: str):
    fetcher, _ = _fetcher_with(_response(PNG_BYTES, raw_mime))
    uri = await fetcher.fetch("https://cdn.example/photo.jpg")

    assert uri is not None
    assert uri.startswith(expected_prefix)
    await fetcher.close()
