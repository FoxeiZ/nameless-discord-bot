"""Brave search provider.

Brave returns plain web results with HTML-laden descriptions, so the snippet is
stripped of tags and unescaped before it reaches the model.
"""

from __future__ import annotations

import html
import re
from typing import ClassVar, cast

from nameless.command.chatbot.search.base import SearchProvider, SearchResponse, SearchResult

__all__ = ["BraveProvider"]

_TAG_RE = re.compile(r"<[^>]+>")


class BraveProvider(SearchProvider):
    name: ClassVar[str] = "brave"

    _ENDPOINT = "https://api.search.brave.com/res/v1/web/search"

    async def search(self, query: str, max_results: int) -> SearchResponse:
        response = await self.client.get(
            self._ENDPOINT,
            params={"q": query, "count": max_results},
            headers={"Accept": "application/json", "X-Subscription-Token": self._api_key},
        )
        response.raise_for_status()
        payload = cast("dict[str, object]", response.json())
        return SearchResponse(results=_parse_results(payload))


def _parse_results(payload: dict[str, object]) -> list[SearchResult]:
    web = payload.get("web")
    if not isinstance(web, dict):
        return []
    raw = cast("dict[str, object]", web).get("results")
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
        title = row.get("title")
        description = row.get("description")
        results.append(
            SearchResult(
                title=_clean(title) if isinstance(title, str) else url,
                url=url,
                snippet=_clean(description) if isinstance(description, str) else "",
            )
        )
    return results


def _clean(text: str) -> str:
    """Strip HTML tags and unescape entities in a provider snippet."""
    return html.unescape(_TAG_RE.sub("", text)).strip()
