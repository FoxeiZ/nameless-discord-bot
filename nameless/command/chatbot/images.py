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
from typing import TYPE_CHECKING

import cachetools
import httpx

if TYPE_CHECKING:
    from nameless.config import NamelessChatbotConfig

__all__ = ["ImageFetcher"]

logger = logging.getLogger(__name__)

_CACHE_MAX_SIZE = 128
_FAILURE_CACHE_MAX_SIZE = 256
_FAILURE_TTL_SECONDS = 300.0


class ImageFetcher:
    """Turn image URLs into data URIs the model endpoint accepts."""

    def __init__(self, config: NamelessChatbotConfig) -> None:
        self._config = config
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

            data_uri = await self._download(url)
            if data_uri is not None:
                self._cache[url] = data_uri
                self._failures.pop(url, None)
            else:
                self._failures[url] = time.monotonic()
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

        content_type = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
        if not content_type.startswith("image/"):
            logger.debug("Skipping non-image response for %s (%s)", url, content_type or "unknown")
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
