from __future__ import annotations

import pytest
from nameless.command.chatbot.search import SearchChain
from nameless.command.chatbot.search.base import SearchProvider, SearchResponse, SearchResult
from nameless.command.chatbot.tools import ToolSpec, build_tool_registry
from nameless.config import NamelessChatbotToolsConfig, NamelessChatbotToolsSearchConfig


class _StubProvider(SearchProvider):
    name = "stub"

    def __init__(self) -> None:
        super().__init__(api_key="k", timeout=1.0)

    async def search(self, query: str, max_results: int) -> SearchResponse:
        return SearchResponse(results=[SearchResult("t", "https://x", "s")])


def _enabled_chain() -> SearchChain:
    return SearchChain([_StubProvider()], 3)


def test_registry_offers_web_search_when_enabled_and_configured():
    registry = build_tool_registry(NamelessChatbotToolsConfig(enabled=True), _enabled_chain())

    assert set(registry) == {"web_search"}
    assert registry["web_search"].announce is True


def test_registry_is_empty_when_disabled():
    registry = build_tool_registry(NamelessChatbotToolsConfig(enabled=False), _enabled_chain())

    assert registry == {}


def test_registry_is_empty_when_no_provider_is_configured():
    registry = build_tool_registry(NamelessChatbotToolsConfig(enabled=True), SearchChain([], 3))

    assert registry == {}


def test_tool_spec_schema_shape():
    registry = build_tool_registry(NamelessChatbotToolsConfig(enabled=True), _enabled_chain())
    spec = registry["web_search"]
    declaration = spec.to_openai()

    assert declaration["type"] == "function"
    assert declaration["function"]["name"] == "web_search"
    # the schema is required on ToolSpec, so assert it there rather than through the
    # SDK's optional "parameters" key
    assert spec.parameters["required"] == ["query"]


def test_tool_spec_announce_defaults_true():
    async def handler(arguments: dict[str, object]) -> str:
        return "ok"

    spec = ToolSpec(name="t", description="d", parameters={}, handler=handler)

    assert spec.announce is True


@pytest.mark.asyncio
async def test_web_search_handler_rejects_an_empty_query():
    registry = build_tool_registry(NamelessChatbotToolsConfig(enabled=True), _enabled_chain())

    result = await registry["web_search"].handler({})

    assert result.startswith("ERROR:")


@pytest.mark.asyncio
async def test_web_search_handler_renders_results():
    registry = build_tool_registry(NamelessChatbotToolsConfig(enabled=True), _enabled_chain())

    result = await registry["web_search"].handler({"query": "anything"})

    assert "https://x" in result


def test_search_config_defaults():
    cfg = NamelessChatbotToolsSearchConfig()

    assert cfg.provider_order == ["tavily", "langsearch"]
    assert cfg.max_results == 5
    assert cfg.tavily_api_key == ""
    assert cfg.langsearch_api_key == ""


def test_tools_config_defaults():
    cfg = NamelessChatbotToolsConfig()

    assert cfg.enabled is False
    assert cfg.max_rounds == 3
    assert cfg.timeout_seconds == 10.0
    assert cfg.max_reply_chars == 600
    assert cfg.announce_tools is True
