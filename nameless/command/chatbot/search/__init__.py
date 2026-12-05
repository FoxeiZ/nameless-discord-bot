"""Web search with an ordered provider chain.

The chain tries each configured provider in order and falls through on an exception,
a timeout, or an empty result. When every provider fails it returns a plain error
string for the model to react to in character, rather than raising into the reply
path. Provider names are logged; keys and request bodies are not.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from nameless.command.chatbot.search.base import SearchProvider, SearchResponse, SearchResult
from nameless.command.chatbot.search.langsearch import LangSearchProvider
from nameless.command.chatbot.search.tavily import TavilyProvider

if TYPE_CHECKING:
    from nameless.config import NamelessChatbotToolsSearchConfig

__all__ = [
    "PROVIDERS",
    "SEARCH_FAILURE_MESSAGE",
    "SearchChain",
    "SearchResult",
    "build_search_chain",
]

logger = logging.getLogger(__name__)

# default priority; config may reorder or drop entries
PROVIDERS: dict[str, type[SearchProvider]] = {
    TavilyProvider.name: TavilyProvider,
    LangSearchProvider.name: LangSearchProvider,
}

SEARCH_FAILURE_MESSAGE = "ERROR: web search is unavailable right now."

_SNIPPET_LIMIT = 400
_TOTAL_LIMIT = 4000


def build_search_chain(config: NamelessChatbotToolsSearchConfig, *, timeout: float) -> list[SearchProvider]:
    """Build the ordered, configured providers named by ``provider_order``.

    A provider is skipped when its name is unknown or when it has no key, so an
    unconfigured provider never appears in the chain.
    """
    chain: list[SearchProvider] = []
    for name in config.provider_order:
        provider_cls = PROVIDERS.get(name)
        if provider_cls is None:
            logger.warning("Ignoring unknown search provider %r in provider_order", name)
            continue
        api_key = _key_for(name, config)
        if not api_key:
            logger.debug("Skipping search provider %s; no api key configured", name)
            continue
        chain.append(provider_cls(api_key=api_key, timeout=timeout))
    return chain


def _key_for(name: str, config: NamelessChatbotToolsSearchConfig) -> str:
    if name == TavilyProvider.name:
        return config.tavily_api_key
    if name == LangSearchProvider.name:
        return config.langsearch_api_key
    return ""


class SearchChain:
    """Runs a query against each provider in order until one answers."""

    def __init__(self, providers: list[SearchProvider], max_results: int) -> None:
        self._providers = providers
        self._max_results = max_results

    @property
    def configured(self) -> bool:
        return bool(self._providers)

    async def close(self) -> None:
        for provider in self._providers:
            await provider.close()

    async def search(self, query: str) -> str:
        """Return a rendered result block, or the failure message when all providers fail."""
        for provider in self._providers:
            try:
                response = await provider.search(query, self._max_results)
            except Exception as exc:
                logger.warning("Search provider %s failed: %s", provider.name, exc)
                continue

            if not response.results and not response.answer:
                logger.warning("Search provider %s returned no results", provider.name)
                continue

            logger.debug("Search provider %s returned %d results", provider.name, len(response.results))
            return _render(response)

        logger.warning("All search providers failed for the current query")
        return SEARCH_FAILURE_MESSAGE


def render_search_response(response: SearchResponse) -> str:
    """Render a response block; exposed for tests and for reuse by other tools."""
    return _render(response)


def _render(response: SearchResponse) -> str:
    lines: list[str] = []
    if response.answer:
        lines.append(f"Summary: {response.answer.strip()}")

    for index, result in enumerate(response.results, start=1):
        snippet = result.snippet.strip()
        if len(snippet) > _SNIPPET_LIMIT:
            snippet = f"{snippet[:_SNIPPET_LIMIT].rstrip()}..."
        lines.append(f"{index}. {result.title.strip()}")
        lines.append(f"   {result.url.strip()}")
        if snippet:
            lines.append(f"   {snippet}")

    rendered = "\n".join(lines)
    if len(rendered) > _TOTAL_LIMIT:
        rendered = f"{rendered[:_TOTAL_LIMIT].rstrip()}\n[truncated]"
    return rendered or SEARCH_FAILURE_MESSAGE


async def search_with_timeout(chain: SearchChain, query: str, timeout: float) -> str:
    """Run a chain search under a hard deadline, returning the failure message on timeout."""
    try:
        return await asyncio.wait_for(chain.search(query), timeout=timeout)
    except TimeoutError:
        logger.warning("Search chain timed out after %.1fs", timeout)
        return SEARCH_FAILURE_MESSAGE
