"""Tavily search provider.

Tavily is built for LLM use: it returns a short ``answer`` alongside ranked results,
so it is the default first provider in the chain.
"""

from __future__ import annotations

from typing import ClassVar, cast

from nameless.command.chatbot.search.base import SearchProvider, SearchResponse, SearchResult

__all__ = ["TavilyProvider"]


class TavilyProvider(SearchProvider):
    name: ClassVar[str] = "tavily"

    _ENDPOINT = "https://api.tavily.com/search"

    async def search(self, query: str, max_results: int) -> SearchResponse:
        response = await self.client.post(
            self._ENDPOINT,
            json={
                "api_key": self._api_key,
                "query": query,
                "max_results": max_results,
                "search_depth": "basic",
                "include_answer": True,
            },
        )
        response.raise_for_status()
        payload = cast("dict[str, object]", response.json())

        answer = payload.get("answer")
        return SearchResponse(
            answer=answer if isinstance(answer, str) and answer.strip() else None,
            results=_parse_results(payload),
        )


def _parse_results(payload: dict[str, object]) -> list[SearchResult]:
    raw = payload.get("results")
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
        content = row.get("content")
        results.append(
            SearchResult(
                title=title if isinstance(title, str) else url,
                url=url,
                snippet=content if isinstance(content, str) else "",
            )
        )
    return results
