"""Fetch remote images and turn them into base64 data URIs.

Some OpenAI-compatible endpoints reject remote ``image_url`` links and accept only
base64-encoded image data. This module fetches the bytes once, checks that the response
really is an image, and caches the resulting data URI so the same buffered image is not
refetched on every turn. A failed fetch is remembered briefly so a dead URL is not
retried on every turn while its line stays buffered.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlparse

import cachetools
import httpx

if TYPE_CHECKING:
    from nameless.config import NamelessChatbotConfig

UrlRefresher = Callable[[str], Awaitable[str | None]]

__all__ = [
    "SUPPORTED_IMAGE_MIME_TYPES",
    "ImageFetcher",
    "UrlRefresher",
    "is_discord_attachment_expired",
    "is_discord_attachment_url",
    "normalize_image_mime_type",
]

logger = logging.getLogger(__name__)

SUPPORTED_IMAGE_MIME_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})
_MIME_ALIASES: dict[str, str] = {"image/jpg": "image/jpeg"}


def normalize_image_mime_type(content_type: str | None) -> str | None:
    """Return the canonical supported image MIME type, or None if unsupported."""
    if not content_type:
        return None
    mime = content_type.split(";")[0].strip().lower()
    mime = _MIME_ALIASES.get(mime, mime)
    return mime if mime in SUPPORTED_IMAGE_MIME_TYPES else None


_CACHE_MAX_SIZE = 128
_FAILURE_CACHE_MAX_SIZE = 256
_FAILURE_TTL_SECONDS = 300.0
_DISCORD_ATTACHMENT_HOSTS = frozenset({"cdn.discordapp.com", "media.discordapp.net"})


def is_discord_attachment_url(url: str) -> bool:
    """Return whether the URL points to a Discord attachment host."""
    try:
        parsed = urlparse(url)
        return parsed.netloc.lower() in _DISCORD_ATTACHMENT_HOSTS and parsed.path.startswith("/attachments/")
    except Exception:
        return False


def is_discord_attachment_expired(
    url: str,
    *,
    buffer_seconds: float = 60.0,
    current_time: float | None = None,
) -> bool:
    """Return whether a Discord attachment signed URL is expired or close to expiry."""
    try:
        parsed = urlparse(url)
        qs = parse_qs(parsed.query)
        ex_param = qs.get("ex")
        if not ex_param:
            return False
        expiry_timestamp = int(ex_param[0], 16)
        now = time.time() if current_time is None else current_time
        return (now + buffer_seconds) >= expiry_timestamp
    except Exception:
        return False


class ImageFetcher:
    """Turn image URLs into data URIs the model endpoint accepts."""

    def __init__(
        self,
        config: NamelessChatbotConfig,
        url_refresher: UrlRefresher | None = None,
    ) -> None:
        self._config = config
        self._url_refresher = url_refresher
        self._cache: cachetools.TTLCache[str, str] = cachetools.TTLCache(
            maxsize=_CACHE_MAX_SIZE,
            ttl=max(config.session_timeout_seconds * 4, 300.0),
        )
        self._failures: cachetools.TTLCache[str, float] = cachetools.TTLCache(
            maxsize=_FAILURE_CACHE_MAX_SIZE,
            ttl=_FAILURE_TTL_SECONDS,
        )
        self._client: httpx.AsyncClient | None = None
        self._lock = asyncio.Lock()

    def set_url_refresher(self, url_refresher: UrlRefresher | None) -> None:
        self._url_refresher = url_refresher

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self._config.vision.image_fetch_timeout,
                follow_redirects=True,
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def fetch(self, url: str) -> str | None:
        """Return a data URI for ``url``, or None when it is not a usable image."""
        if url in self._cache:
            return self._cache[url]
        if url in self._failures:
            logger.debug("Skipping image %s; a recent fetch failed", url)
            return None

        async with self._lock:
            if url in self._cache:
                return self._cache[url]
            if url in self._failures:
                return None

            data_uri: str | None = None
            target_url = url
            refreshed_url: str | None = None
            refresh_attempted = False

            # preemptively refresh expired Discord attachment signatures before making a doomed GET
            if (
                self._url_refresher is not None
                and is_discord_attachment_url(url)
                and is_discord_attachment_expired(url)
            ):
                refresh_attempted = True
                logger.debug("Discord attachment URL %s has expired signature; refreshing", url)
                try:
                    refreshed_url = await self._url_refresher(url)
                except Exception as exc:
                    logger.warning("Failed to refresh expired Discord attachment %s: %s", url, exc)
                if refreshed_url is not None:
                    target_url = refreshed_url

            data_uri = await self._download(target_url)

            # fallback: if original unexpired download failed on a Discord attachment, attempt refresh once
            if (
                data_uri is None
                and not refresh_attempted
                and self._url_refresher is not None
                and is_discord_attachment_url(url)
            ):
                logger.debug("Download failed for Discord attachment %s; attempting refresh fallback", url)
                try:
                    refreshed_url = await self._url_refresher(url)
                except Exception as exc:
                    logger.warning("Failed to refresh Discord attachment %s: %s", url, exc)
                if refreshed_url is not None:
                    data_uri = await self._download(refreshed_url)

            if data_uri is not None:
                self._cache[url] = data_uri
                self._failures.pop(url, None)
                if refreshed_url is not None:
                    self._cache[refreshed_url] = data_uri
                    self._failures.pop(refreshed_url, None)
            else:
                self._failures[url] = time.monotonic()
                if refreshed_url is not None:
                    self._failures[refreshed_url] = time.monotonic()
            return data_uri

    def cached_size(self, url: str) -> int | None:
        """Length of the cached data URI, or None when it is not currently cached.

        Reads the cache only; it never downloads, so callers such as the history
        preview can report payload size without making a network request.
        """
        data_uri = self._cache.get(url)
        return len(data_uri) if data_uri is not None else None

    async def _download(self, url: str) -> str | None:
        try:
            response = await self.client.get(url)
            response.raise_for_status()
        except Exception as exc:
            logger.warning("Failed to fetch image %s: %s", url, exc)
            return None

        raw_content_type = response.headers.get("content-type")
        content_type = normalize_image_mime_type(raw_content_type)
        if content_type is None:
            logger.debug("Skipping unsupported image response for %s (%s)", url, raw_content_type or "unknown")
            return None

        body = response.content
        if len(body) > self._config.vision.image_max_bytes:
            logger.warning(
                "Image %s is %d bytes, above the %d byte cap; skipping",
                url,
                len(body),
                self._config.vision.image_max_bytes,
            )
            return None

        encoded = base64.b64encode(body).decode()
        return f"data:{content_type};base64,{encoded}"
