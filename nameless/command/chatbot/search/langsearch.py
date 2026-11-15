"""LangSearch provider.

LangSearch returns plain web results behind a ``data.webPages.value`` envelope and a
Bearer token. Snippet mode is used (no ``contents`` key), because the rendered block
is truncated far below the 5000-character full-text ceiling anyway, so requesting page
text would spend the daily token allowance on content that is discarded.
"""

from __future__ import annotations

import html
import re
from typing import ClassVar, cast

from nameless.command.chatbot.search.base import SearchProvider, SearchResponse, SearchResult

__all__ = ["LangSearchProvider"]

_TAG_RE = re.compile(r"<[^>]+>")


class LangSearchProvider(SearchProvider):
    name: ClassVar[str] = "langsearch"

    _ENDPOINT = "https://api.langsearch.com/v1/web-search"

    async def search(self, query: str, max_results: int) -> SearchResponse:
        response = await self.client.post(
            self._ENDPOINT,
            json={"query": query, "count": max_results},
            headers={"Authorization": f"Bearer {self._api_key}"},
        )
        response.raise_for_status()
        payload = cast("dict[str, object]", response.json())
        return SearchResponse(results=_parse_results(payload))


def _parse_results(payload: dict[str, object]) -> list[SearchResult]:
    """Read ``data.webPages.value``, tolerating a missing level at each step."""
    data = payload.get("data")
    if not isinstance(data, dict):
        return []
    web_pages = cast("dict[str, object]", data).get("webPages")
    if not isinstance(web_pages, dict):
        return []
    raw = cast("dict[str, object]", web_pages).get("value")
    if not isinstance(raw, list):
        return []

    results: list[SearchResult] = []
    for entry in cast("list[object]", raw):
        if not isinstance(entry, dict):
            continue
        row = cast("dict[str, object]", entry)
        url = row.get("url")
        if not isinstance(url, str) or not url:
            continue
        title = row.get("name")
        # text mode replaces snippet; prefer it when a provider returns it anyway
        body = row.get("text") or row.get("snippet")
        results.append(
            SearchResult(
                title=_clean(title) if isinstance(title, str) else url,
                url=url,
                snippet=_clean(body) if isinstance(body, str) else "",
            )
        )
    return results


def _clean(text: str) -> str:
    """Strip HTML tags and unescape entities in a provider snippet."""
    return html.unescape(_TAG_RE.sub("", text)).strip()
