"""Function-calling tool registry.

A tool is described by a name, a description, a JSON schema, an async handler, and an
``announce`` flag. The flag is a property of the tool, not of any particular caller:
the generating loop asks the registry which of a round's calls are announcing ones, so
a future tool that must stay quiet only has to declare ``announce=False`` in code.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import discord

from nameless.command.chatbot.search import SearchChain, search_with_timeout

if TYPE_CHECKING:
    from openai.types.chat import ChatCompletionToolParam
    from openai.types.shared_params.function_definition import FunctionDefinition
    from openai.types.shared_params.function_parameters import FunctionParameters

    from nameless.config import NamelessChatbotToolsConfig

__all__ = ["ToolContext", "ToolSpec", "build_tool_registry"]


@dataclass(frozen=True, slots=True)
class ToolContext:
    """Discord invocation context threaded through to tool handlers."""

    guild: discord.Guild | None
    channel: discord.abc.GuildChannel | None
    author: discord.Member | discord.User
    bot_owner_ids: frozenset[int]


ToolHandler = Callable[[dict[str, object], ToolContext | None], Awaitable[str]]

_ERR_NO_SERVER = "ERROR: no server context here"
_ERR_NO_CHANNEL = "ERROR: no channel context here"
_ERR_FORBIDDEN = "ERROR: cannot read that member (missing permission)"
_ERR_NO_MATCH = "ERROR: no member matches that name"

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

_SERVER_INFO_DESCRIPTION = (
    "Get information about the current Discord server (name, member count, owner, creation date, boosts)."
)

_SERVER_INFO_SCHEMA: FunctionParameters = {
    "type": "object",
    "properties": {},
}

_USER_INFO_DESCRIPTION = (
    "Get information about a Discord user in this server (join date, account creation date, roles)."
)

_USER_INFO_SCHEMA: FunctionParameters = {
    "type": "object",
    "properties": {
        "user": {
            "type": "string",
            "description": "User mention, ID, or username/display name.",
        }
    },
    "required": ["user"],
}

_LIST_MEMBERS_DESCRIPTION = (
    "List members in this Discord server (paginated, by newest or oldest joiners)."
)

_LIST_MEMBERS_SCHEMA: FunctionParameters = {
    "type": "object",
    "properties": {
        "limit": {
            "type": "integer",
            "description": "Number of members per page (default 5, capped).",
        },
        "page": {
            "type": "integer",
            "description": "Page number (1-based, default 1).",
        },
        "order": {
            "type": "string",
            "enum": ["newest", "oldest"],
            "description": "Sort order by join date: 'newest' (default) or 'oldest'.",
        },
    },
}

_CHANNEL_INFO_DESCRIPTION = (
    "Get information about the current Discord channel (name, category, topic, slowmode, NSFW)."
)

_CHANNEL_INFO_SCHEMA: FunctionParameters = {
    "type": "object",
    "properties": {},
}

_SERVER_EMOJIS_DESCRIPTION = (
    "List custom emojis available in this Discord server, optionally filtered by name."
)

_SERVER_EMOJIS_SCHEMA: FunctionParameters = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": "Optional search term to filter emoji names.",
        },
        "limit": {
            "type": "integer",
            "description": "Max emojis to return (default 5, capped at 6).",
        },
    },
}

_MENTION_RE = re.compile(r"^<@!?(\d+)>$")


def _clean_str(val: str) -> str:
    """Flatten newlines, tabs, and excess whitespace to single spaces."""
    return " ".join(val.split())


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


async def _server_info_handler(arguments: dict[str, object], context: ToolContext | None = None) -> str:
    if context is None or context.guild is None:
        return _ERR_NO_SERVER

    guild = context.guild
    server_owner = f"'@{_clean_str(guild.owner.display_name)}'" if guild.owner else f"<@{guild.owner_id}>"

    bot_owner_part = ""
    if context.bot_owner_ids:
        operators: list[str] = []
        for owner_id in sorted(context.bot_owner_ids):
            m = guild.get_member(owner_id)
            operators.append(f"'@{_clean_str(m.display_name)}'" if m else f"<@{owner_id}>")
        bot_owner_part = f" | owner (bot operator): {', '.join(operators)}"

    created = guild.created_at.strftime("%Y-%m-%d")
    return (
        f"Server: {_clean_str(guild.name)} | id {guild.id} | owner (server): {server_owner}{bot_owner_part} | "
        f"{guild.member_count} members | created {created} | boosts: {guild.premium_subscription_count}"
    )


async def _user_info_handler(arguments: dict[str, object], context: ToolContext | None = None) -> str:
    if context is None or context.guild is None:
        return _ERR_NO_SERVER

    raw_user = arguments.get("user")
    if not isinstance(raw_user, str) or not raw_user.strip():
        return _ERR_NO_MATCH

    query = raw_user.strip()
    guild = context.guild

    try:
        member: discord.Member | None = None
        mention_match = _MENTION_RE.match(query)
        if mention_match:
            member = guild.get_member(int(mention_match.group(1)))
        elif query.isdigit():
            member = guild.get_member(int(query))

        if member is None:
            query_lower = query.lower().removeprefix("@")
            for m in guild.members:
                if (
                    m.name.lower() == query_lower
                    or m.display_name.lower() == query_lower
                    or (m.global_name and m.global_name.lower() == query_lower)
                ):
                    member = m
                    break

        if member is None:
            return _ERR_NO_MATCH

        all_roles = [r.name for r in member.roles if r.name != "@everyone"]
        total_roles = len(all_roles)
        if total_roles == 0:
            roles_str = "none"
        else:
            capped = all_roles[:5]
            roles_str = f"{', '.join(_clean_str(r) for r in capped)} ({len(capped)} of {total_roles})"

        joined = member.joined_at.strftime("%Y-%m-%d") if member.joined_at else "unknown"
        created = member.created_at.strftime("%Y-%m-%d")
        return (
            f"User: '@{_clean_str(member.display_name)}' | joined {joined} | account created {created} | "
            f"roles: {roles_str}"
        )
    except discord.Forbidden:
        return _ERR_FORBIDDEN


def _make_list_members_handler(max_allowed: int) -> ToolHandler:
    async def _list_members_handler(arguments: dict[str, object], context: ToolContext | None = None) -> str:
        if context is None or context.guild is None:
            return _ERR_NO_SERVER

        guild = context.guild
        raw_limit = arguments.get("limit")
        limit = min(raw_limit, max_allowed) if isinstance(raw_limit, int) and raw_limit > 0 else min(5, max_allowed)

        raw_page = arguments.get("page")
        page = raw_page if isinstance(raw_page, int) and raw_page > 0 else 1

        order = arguments.get("order")
        is_oldest = isinstance(order, str) and order.lower() == "oldest"

        sorted_members = sorted(
            guild.members,
            key=lambda m: m.joined_at or datetime.min.replace(tzinfo=UTC),
            reverse=not is_oldest,
        )
        total = guild.member_count or len(guild.members)
        start = (page - 1) * limit
        end = start + limit
        selected = sorted_members[start:end]

        if not selected and total > 0 and start >= total:
            return f"Showing 0 of {total} members (page {page} is beyond total members)"

        order_label = "oldest first" if is_oldest else "newest joiners first"
        page_suffix = f" (page {page}, {order_label})" if page > 1 else f" ({order_label})"
        formatted = [
            f"'@{_clean_str(m.display_name)}' ({m.joined_at.strftime('%Y-%m-%d') if m.joined_at else 'unknown'})"
            for m in selected
        ]
        return f"Showing {len(selected)} of {total} members{page_suffix}: {', '.join(formatted)}"

    return _list_members_handler


async def _channel_info_handler(arguments: dict[str, object], context: ToolContext | None = None) -> str:
    if context is None or context.channel is None:
        return _ERR_NO_CHANNEL

    channel = context.channel
    ch_name = getattr(channel, "name", "unknown")
    category = getattr(channel, "category", None)
    cat_name = _clean_str(category.name) if category is not None and getattr(category, "name", None) else "none"

    raw_topic = getattr(channel, "topic", None)
    topic = _clean_str(raw_topic) if isinstance(raw_topic, str) and raw_topic.strip() else "none"
    if len(topic) > 60:
        topic = f"{topic[:57]}..."

    slowmode = getattr(channel, "slowmode_delay", 0)
    is_nsfw = getattr(channel, "is_nsfw", lambda: False)
    nsfw = is_nsfw() if callable(is_nsfw) else bool(getattr(channel, "nsfw", False))

    ch_type = channel.__class__.__name__
    return (
        f"Channel: #{_clean_str(ch_name)} ({ch_type}) | category: {cat_name} | "
        f"topic: {topic} | slowmode: {slowmode}s | nsfw: {str(nsfw).lower()}"
    )


async def _server_emojis_handler(arguments: dict[str, object], context: ToolContext | None = None) -> str:
    if context is None or context.guild is None:
        return _ERR_NO_SERVER

    guild = context.guild
    emojis = list(guild.emojis)
    if not emojis:
        return "Server emojis: none configured"

    raw_query = arguments.get("query")
    if isinstance(raw_query, str) and raw_query.strip():
        q = raw_query.strip().lower()
        emojis = [e for e in emojis if q in e.name.lower()]
        if not emojis:
            return f"Server emojis: no emojis match '{_clean_str(q)}'"

    raw_limit = arguments.get("limit")
    limit = min(raw_limit, 6) if isinstance(raw_limit, int) and raw_limit > 0 else 5

    selected_tokens: list[str] = []
    header = f"Server emojis ({len(emojis)} total):"
    for e in emojis:
        tag = f"<{'a' if e.animated else ''}:{e.name}:{e.id}>"
        candidate = f"{header} {' '.join([*selected_tokens, tag])}"
        if len(candidate) > 190 or len(selected_tokens) >= limit:
            break
        selected_tokens.append(tag)

    if not selected_tokens and emojis:
        first = emojis[0]
        selected_tokens.append(f"<{'a' if first.animated else ''}:{first.name}:{first.id}>")

    return f"Server emojis ({len(selected_tokens)} of {len(guild.emojis)}): {' '.join(selected_tokens)}"


def build_tool_registry(
    config: NamelessChatbotToolsConfig,
    chain: SearchChain,
) -> dict[str, ToolSpec]:
    """Build the registry, or an empty one when tools are off or unconfigured.

    ``web_search`` is offered only when tools are enabled and the search chain holds at
    least one configured provider. With no key the tool is never offered, so the model
    cannot claim to search.

    Discord tools (``server_info``, ``user_info``, ``list_members``) are offered when
    tools and discord tools are both enabled in config.
    """
    if not config.enabled:
        return {}

    registry: dict[str, ToolSpec] = {}

    if chain.configured:
        timeout = config.timeout_seconds

        async def web_search(arguments: dict[str, object], context: ToolContext | None = None) -> str:
            query = arguments.get("query")
            if not isinstance(query, str) or not query.strip():
                return "ERROR: web search needs a non-empty query"
            return await search_with_timeout(chain, query.strip(), timeout)

        registry["web_search"] = ToolSpec(
            name="web_search",
            description=_SEARCH_DESCRIPTION,
            parameters=_SEARCH_SCHEMA,
            handler=web_search,
        )

    if config.discord.enabled:
        registry["server_info"] = ToolSpec(
            name="server_info",
            description=_SERVER_INFO_DESCRIPTION,
            parameters=_SERVER_INFO_SCHEMA,
            handler=_server_info_handler,
            announce=False,
        )
        registry["user_info"] = ToolSpec(
            name="user_info",
            description=_USER_INFO_DESCRIPTION,
            parameters=_USER_INFO_SCHEMA,
            handler=_user_info_handler,
            announce=False,
        )
        registry["list_members"] = ToolSpec(
            name="list_members",
            description=_LIST_MEMBERS_DESCRIPTION,
            parameters=_LIST_MEMBERS_SCHEMA,
            handler=_make_list_members_handler(config.discord.max_members_listed),
            announce=False,
        )
        registry["channel_info"] = ToolSpec(
            name="channel_info",
            description=_CHANNEL_INFO_DESCRIPTION,
            parameters=_CHANNEL_INFO_SCHEMA,
            handler=_channel_info_handler,
            announce=False,
        )
        registry["server_emojis"] = ToolSpec(
            name="server_emojis",
            description=_SERVER_EMOJIS_DESCRIPTION,
            parameters=_SERVER_EMOJIS_SCHEMA,
            handler=_server_emojis_handler,
            announce=False,
        )

    return registry
