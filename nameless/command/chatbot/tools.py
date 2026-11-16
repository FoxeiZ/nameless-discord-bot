"""Function-calling tool registry.

A tool is described by a name, a description, a JSON schema, an async handler, and an
``announce`` flag. The flag is a property of the tool, not of any particular caller:
the generating loop asks the registry which of a round's calls are announcing ones, so
a future tool that must stay quiet only has to declare ``announce=False`` in code.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from nameless.command.chatbot.search import SearchChain, search_with_timeout

if TYPE_CHECKING:
    from openai.types.chat import ChatCompletionToolParam
    from openai.types.shared_params.function_definition import FunctionDefinition
    from openai.types.shared_params.function_parameters import FunctionParameters

    from nameless.config import NamelessChatbotToolsConfig

__all__ = ["ToolSpec", "build_tool_registry"]

ToolHandler = Callable[[dict[str, object]], Awaitable[str]]

_SEARCH_DESCRIPTION = (
    "Search the web for current facts, news, prices, versions, or anything you cannot "
    "verify from the conversation. Returns short titled snippets."
)

_SEARCH_SCHEMA: FunctionParameters = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": "The search query, phrased for a search engine.",
        }
    },
    "required": ["query"],
}


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """One callable tool offered to the model."""

    name: str
    description: str
    parameters: FunctionParameters
    handler: ToolHandler
    announce: bool = True

    def to_openai(self) -> ChatCompletionToolParam:
        """The tool declaration in the chat-completions ``tools`` format."""
        function: FunctionDefinition = {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
        }
        return {"type": "function", "function": function}


def build_tool_registry(
    config: NamelessChatbotToolsConfig,
    chain: SearchChain,
) -> dict[str, ToolSpec]:
    """Build the registry, or an empty one when tools are off or unconfigured.

    ``web_search`` is offered only when tools are enabled and the search chain holds at
    least one configured provider. With no key the tool is never offered, so the model
    cannot claim to search.
    """
    if not config.enabled or not chain.configured:
        return {}

    timeout = config.timeout_seconds

    async def web_search(arguments: dict[str, object]) -> str:
        query = arguments.get("query")
        if not isinstance(query, str) or not query.strip():
            return "ERROR: web search needs a non-empty query"
        return await search_with_timeout(chain, query.strip(), timeout)

    return {
        "web_search": ToolSpec(
            name="web_search",
            description=_SEARCH_DESCRIPTION,
            parameters=_SEARCH_SCHEMA,
            handler=web_search,
        )
    }
