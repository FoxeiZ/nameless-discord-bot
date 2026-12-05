"""Search provider abstraction.

A provider is a small adapter over one web-search API. Each provider owns a lazily
created ``httpx.AsyncClient`` and reports whether it is configured, so a chain can
skip a provider that cannot serve a query. Providers never raise out of the chain:
a failure is caught per provider, named in a warning, and the next one is tried.
"""

from __future__ import annotations

import abc
from dataclasses import dataclass
from typing import ClassVar

import httpx

__all__ = ["SearchProvider", "SearchResponse", "SearchResult"]


@dataclass(frozen=True, slots=True)
class SearchResult:
    """One web result: a title, its url, and a short text snippet."""

    title: str
    url: str
    snippet: str


@dataclass(frozen=True, slots=True)
class SearchResponse:
    """One provider response: an optional summary plus the ranked results.

    Most providers only return results. Tavily additionally returns a synthesized
    ``answer`` for the query, which is carried here so the rendering step can put it
    in front of the list rather than discarding it.
    """

    results: list[SearchResult]
    answer: str | None = None


class SearchProvider(abc.ABC):
    """Base class for one web search provider."""

    name: ClassVar[str]

    def __init__(self, *, api_key: str, timeout: float) -> None:
        self._api_key = api_key
        self._timeout = timeout
        self._client: httpx.AsyncClient | None = None

    @property
    def configured(self) -> bool:
        """Whether the provider has the credentials it needs to run."""
        return bool(self._api_key)

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self._timeout, follow_redirects=True)
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    @abc.abstractmethod
    async def search(self, query: str, max_results: int) -> SearchResponse:
        """Return results for ``query``, or raise so the chain can fall through."""
