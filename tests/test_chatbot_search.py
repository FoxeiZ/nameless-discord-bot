from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from nameless.command.chatbot.search import (
    SEARCH_FAILURE_MESSAGE,
    SearchChain,
    build_search_chain,
)
from nameless.command.chatbot.search.base import SearchProvider, SearchResponse, SearchResult
from nameless.command.chatbot.search.langsearch import LangSearchProvider
from nameless.command.chatbot.search.tavily import TavilyProvider
from nameless.config import NamelessChatbotToolsSearchConfig

SEARCH_CFG = NamelessChatbotToolsSearchConfig


def _json_response(payload: object, status: int = 200) -> MagicMock:
    resp = MagicMock()
    resp.json = MagicMock(return_value=payload)
    resp.status_code = status
    if status >= 400:
        resp.raise_for_status.side_effect = httpx.HTTPStatusError("err", request=MagicMock(), response=resp)
    else:
        resp.raise_for_status = MagicMock()
    return resp


def _tavily(payload: object, *, key: str = "k") -> tuple[TavilyProvider, MagicMock]:
    provider = TavilyProvider(api_key=key, timeout=5.0)
    client = MagicMock()
    client.post = AsyncMock(return_value=_json_response(payload))
    client.aclose = AsyncMock()
    provider._client = client
    return provider, client


def _langsearch(payload: object, *, key: str = "k") -> tuple[LangSearchProvider, MagicMock]:
    provider = LangSearchProvider(api_key=key, timeout=5.0)
    client = MagicMock()
    client.post = AsyncMock(return_value=_json_response(payload))
    client.aclose = AsyncMock()
    provider._client = client
    return provider, client


class _StubProvider(SearchProvider):
    name = "stub"

    def __init__(self, *, outcome: str = "ok", results: list[SearchResult] | None = None) -> None:
        super().__init__(api_key="k", timeout=1.0)
        self._outcome = outcome
        self._results = results if results is not None else [SearchResult("t", "https://x", "s")]

    async def search(self, query: str, max_results: int) -> SearchResponse:
        if self._outcome == "raise":
            raise RuntimeError("boom")
        if self._outcome == "empty":
            return SearchResponse(results=[])
        return SearchResponse(results=self._results)


@pytest.mark.asyncio
async def test_tavily_parses_answer_and_results():
    provider, client = _tavily(
        {
            "answer": "the answer is 42",
            "results": [
                {"title": "First", "url": "https://a.example", "content": "snippet a"},
                {"title": "Second", "url": "https://b.example", "content": "snippet b"},
            ],
        }
    )

    response = await provider.search("query", 5)

    assert response.answer == "the answer is 42"
    assert [r.url for r in response.results] == ["https://a.example", "https://b.example"]
    body = client.post.call_args.kwargs["json"]
    assert body["api_key"] == "k"
    assert body["max_results"] == 5
    await provider.close()


@pytest.mark.asyncio
async def test_tavily_skips_entries_without_a_url():
    provider, _ = _tavily({"results": [{"title": "no url"}, {"url": "https://ok.example"}]})

    response = await provider.search("query", 5)

    assert [r.url for r in response.results] == ["https://ok.example"]
    await provider.close()


@pytest.mark.asyncio
async def test_tavily_ignores_blank_answer():
    provider, _ = _tavily({"answer": "   ", "results": [{"url": "https://a.example"}]})

    response = await provider.search("query", 5)

    assert response.answer is None
    await provider.close()


@pytest.mark.asyncio
async def test_langsearch_parses_results_and_strips_html():
    provider, client = _langsearch(
        {
            "code": 200,
            "data": {
                "webPages": {
                    "value": [
                        {
                            "name": "Tom &amp; Jerry",
                            "url": "https://a.example",
                            "snippet": "a <b>bold</b> snippet",
                        }
                    ]
                }
            },
        }
    )

    response = await provider.search("query", 3)

    assert response.results[0].title == "Tom & Jerry"
    assert response.results[0].url == "https://a.example"
    assert response.results[0].snippet == "a bold snippet"
    assert response.answer is None
    assert client.post.call_args.kwargs["json"] == {"query": "query", "count": 3}
    assert client.post.call_args.kwargs["headers"]["Authorization"] == "Bearer k"
    await provider.close()


@pytest.mark.asyncio
async def test_langsearch_prefers_text_over_snippet():
    provider, _ = _langsearch(
        {
            "data": {
                "webPages": {
                    "value": [
                        {"name": "T", "url": "https://a.example", "text": "full text", "snippet": "short"}
                    ]
                }
            }
        }
    )

    response = await provider.search("query", 3)

    assert response.results[0].snippet == "full text"
    await provider.close()


@pytest.mark.asyncio
async def test_langsearch_skips_entries_without_a_url():
    provider, _ = _langsearch(
        {"data": {"webPages": {"value": [{"name": "no url"}, {"url": "https://ok.example"}]}}}
    )

    response = await provider.search("query", 3)

    assert [r.url for r in response.results] == ["https://ok.example"]
    await provider.close()


@pytest.mark.asyncio
async def test_langsearch_handles_a_missing_envelope():
    provider, _ = _langsearch({"code": 200, "msg": None})

    response = await provider.search("query", 3)

    assert response.results == []
    await provider.close()


def test_build_search_chain_skips_unkeyed_providers():
    cfg = SEARCH_CFG(tavily_api_key="has", langsearch_api_key="")

    chain = build_search_chain(cfg, timeout=5.0)

    assert [p.name for p in chain] == ["tavily"]


def test_build_search_chain_follows_configured_order():
    cfg = SEARCH_CFG(
        provider_order=["langsearch", "tavily"],
        tavily_api_key="t",
        langsearch_api_key="l",
    )

    chain = build_search_chain(cfg, timeout=5.0)

    assert [p.name for p in chain] == ["langsearch", "tavily"]


def test_build_search_chain_ignores_unknown_names():
    cfg = SEARCH_CFG(provider_order=["nope", "tavily"], tavily_api_key="t")

    chain = build_search_chain(cfg, timeout=5.0)

    assert [p.name for p in chain] == ["tavily"]


def test_search_keys_fall_back_to_environment(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TAVILY_API_KEY", "env-tavily")
    monkeypatch.setenv("LANGSEARCH_API_KEY", "env-langsearch")

    cfg = SEARCH_CFG()

    assert cfg.tavily_api_key == "env-tavily"
    assert cfg.langsearch_api_key == "env-langsearch"


@pytest.mark.asyncio
async def test_chain_returns_the_first_success():
    chain = SearchChain([_StubProvider(results=[SearchResult("t", "https://x", "s")]), _StubProvider(outcome="raise")], 3)

    rendered = await chain.search("query")

    assert "https://x" in rendered
    assert SEARCH_FAILURE_MESSAGE not in rendered


@pytest.mark.asyncio
async def test_chain_falls_through_on_error():
    chain = SearchChain(
        [
            _StubProvider(outcome="raise"),
            _StubProvider(results=[SearchResult("backup", "https://backup", "s")]),
        ],
        3,
    )

    rendered = await chain.search("query")

    assert "backup" in rendered


@pytest.mark.asyncio
async def test_chain_falls_through_on_empty_result():
    chain = SearchChain(
        [
            _StubProvider(outcome="empty"),
            _StubProvider(results=[SearchResult("backup", "https://backup", "s")]),
        ],
        3,
    )

    rendered = await chain.search("query")

    assert "backup" in rendered


@pytest.mark.asyncio
async def test_chain_returns_failure_message_when_all_fail():
    chain = SearchChain([_StubProvider(outcome="raise"), _StubProvider(outcome="empty")], 3)

    rendered = await chain.search("query")

    assert rendered == SEARCH_FAILURE_MESSAGE


@pytest.mark.asyncio
async def test_chain_reports_unconfigured():
    chain = SearchChain([], 3)

    assert chain.configured is False


@pytest.mark.asyncio
async def test_chain_renders_answer_and_truncates_snippets():
    long_snippet = "x" * 600
    provider = _StubProvider(results=[SearchResult("t", "https://x", long_snippet)])
    chain = SearchChain([provider], 3)

    rendered = await chain.search("query")

    assert "..." in rendered
    assert len(rendered) < 600
