from __future__ import annotations

import logging
from collections import OrderedDict
from typing import TYPE_CHECKING, Final, cast

import httpx

from nameless.command.music_downloader.metadata.jsonutil import as_mapping, as_sequence

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = ["InnerTubeClient", "JsonObject", "find_album_browse_id"]

logger = logging.getLogger("MusicDownloaderMetadata")

JsonObject = dict[str, object]

# undocumented YouTube Music web endpoint; it can change or start rejecting
# traffic without notice, so every failure must degrade to None
_BASE_URL: Final[str] = "https://music.youtube.com/youtubei/v1"
_API_KEY: Final[str] = "AIzaSyDkZV5Q2b1e0Qf4Zc0wRjM3vW3rmpZ_mD0"
_HEADERS: Final[dict[str, str]] = {
    "Content-Type": "application/json",
    "User-Agent": "Mozilla/5.0",
    "Origin": "https://music.youtube.com",
    "Referer": "https://music.youtube.com/",
}
_CLIENT_CONTEXT: Final[dict[str, object]] = {
    "client": {
        "clientName": "WEB_REMIX",
        "clientVersion": "1.20210912.07.00",
    },
}
_DEFAULT_CACHE_SIZE: Final[int] = 128


def _find_browse_id(node: object, prefix: str) -> str | None:
    mapping = as_mapping(node)
    if mapping is not None:
        for key, value in mapping.items():
            endpoint = as_mapping(value)
            if key == "browseEndpoint" and endpoint is not None:
                browse_id = endpoint.get("browseId")
                if isinstance(browse_id, str) and browse_id.startswith(prefix):
                    return browse_id
            found = _find_browse_id(value, prefix)
            if found is not None:
                return found
        return None

    for item in as_sequence(node):
        found = _find_browse_id(item, prefix)
        if found is not None:
            return found
    return None


def find_album_browse_id(next_payload: Mapping[str, object]) -> str | None:
    """Return the first `MPREb...` album id in a `next` response, if any."""

    return _find_browse_id(next_payload, "MPREb")


class InnerTubeClient:
    """Minimal async YouTube Music InnerTube client.

    The response cache is owned by this instance and bounded, so it never
    outlives the client. Network and parse failures return `None`; callers
    treat metadata as best-effort and never fail a download over it.
    """

    def __init__(self, session: httpx.AsyncClient, *, cache_size: int = _DEFAULT_CACHE_SIZE) -> None:
        self._session = session
        self._cache_size = max(0, cache_size)
        self._cache: OrderedDict[str, JsonObject] = OrderedDict()

    async def fetch_next(self, video_id: str) -> JsonObject | None:
        return await self._fetch_cached("next", f"next:{video_id}", {"videoId": video_id})

    async def fetch_browse(self, browse_id: str) -> JsonObject | None:
        return await self._fetch_cached("browse", f"browse:{browse_id}", {"browseId": browse_id})

    async def _fetch_cached(self, endpoint: str, key: str, payload: dict[str, object]) -> JsonObject | None:
        if self._cache_size:
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                return cached

        data = await self._fetch(endpoint, payload)
        if data is not None and self._cache_size:
            self._cache[key] = data
            self._cache.move_to_end(key)
            while len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
        return data

    async def _fetch(self, endpoint: str, payload: dict[str, object]) -> JsonObject | None:
        body = dict(payload)
        body["context"] = _CLIENT_CONTEXT
        try:
            response = await self._session.post(
                f"{_BASE_URL}/{endpoint}",
                params={"key": _API_KEY},
                json=body,
                headers=_HEADERS,
            )
            response.raise_for_status()
            parsed = cast("object", response.json())
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug("InnerTube %s request failed: %s", endpoint, exc)
            return None

        if not isinstance(parsed, dict):
            logger.debug("InnerTube %s returned a non-object payload", endpoint)
            return None
        return cast("JsonObject", parsed)
