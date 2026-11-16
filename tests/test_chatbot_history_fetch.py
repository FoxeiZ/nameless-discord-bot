"""The /chatbot history fetch command.

Kept apart from the other cog tests because it needs both a real database (the
command persists what it fetches) and a channel whose history can be inspected
for the ids it was actually queried with.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from conftest import invoke_command
from nameless.command.chatbot.cog import ChatbotCog, _collect_history
from nameless.command.chatbot.models import GuildChatbotState
from nameless.config import NamelessConfig
from nameless.db import db
from nameless.db.migrations import upgrade_to_head
from nameless.db.repositories import ChatbotMessageRepository

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, AsyncIterator

CHANNEL_ID = 6200
GUILD_ID = 4300
BASE_TIME = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture(scope="module")
def fetch_db_path() -> Path:
    return Path("test_chatbot_history_fetch.db")


@pytest.fixture(scope="module", autouse=True)
async def setup_fetch_db(fetch_db_path: Path) -> AsyncGenerator[None, None]:
    if fetch_db_path.exists():
        fetch_db_path.unlink()
    await db.init(f"sqlite+aiosqlite:///{fetch_db_path}")
    await upgrade_to_head(f"sqlite+aiosqlite:///{fetch_db_path}")
    yield
    await db.dispose()
    if fetch_db_path.exists():
        fetch_db_path.unlink()


def make_message(
    message_id: int,
    content: str,
    *,
    author_id: int = 2000,
    author_name: str = "Alice",
    is_bot: bool = False,
    image_urls: list[str] | None = None,
    seconds: int = 0,
) -> MagicMock:
    msg = MagicMock(spec=discord.Message)
    msg.id = message_id
    msg.clean_content = content
    msg.channel = MagicMock(spec=discord.TextChannel)
    msg.channel.id = CHANNEL_ID
    msg.guild = MagicMock()
    msg.guild.id = GUILD_ID
    msg.author = MagicMock(spec=discord.Member)
    msg.author.id = author_id
    msg.author.display_name = author_name
    msg.author.bot = is_bot
    msg.created_at = BASE_TIME.replace(second=seconds)
    msg.reference = None

    attachments = []
    for url in image_urls or []:
        attachment = MagicMock()
        attachment.url = url
        attachment.content_type = "image/png"
        attachment.filename = url.rsplit("/", 1)[-1]
        attachments.append(attachment)
    msg.attachments = attachments
    msg.embeds = []
    return msg


class RecordingChannel:
    """A text channel that records the arguments each history call was given."""

    def __init__(self, messages: list[MagicMock]) -> None:
        self.calls: list[dict[str, object]] = []
        self.channel = MagicMock(spec=discord.TextChannel)
        self.channel.id = CHANNEL_ID
        self.channel.guild = MagicMock()
        self.channel.guild.id = GUILD_ID
        self._messages = messages
        channel = self.channel

        def _history(**kwargs: object) -> AsyncIterator[MagicMock]:
            self.calls.append(kwargs)
            return self._stream()

        channel.history = _history

    async def _stream(self) -> AsyncIterator[MagicMock]:
        for message in self._messages:
            yield message


def build_cog(channel: RecordingChannel | None = None) -> tuple[MagicMock, ChatbotCog]:
    bot = MagicMock()
    bot.config = NamelessConfig()
    bot.is_owner = AsyncMock(return_value=True)
    bot_user = MagicMock(spec=discord.ClientUser)
    bot_user.id = 1000
    bot_user.name = "huahua"
    bot_user.display_name = "huahua"
    bot.user = bot_user
    if channel is not None:
        bot.get_channel = MagicMock(return_value=channel.channel)
    cog = ChatbotCog(bot)
    cog._guild_cache[GUILD_ID] = GuildChatbotState(guild_id=GUILD_ID, channel_id=CHANNEL_ID, is_enabled=True)
    return bot, cog


def build_interaction() -> MagicMock:
    interaction = MagicMock()
    interaction.guild_id = GUILD_ID
    interaction.user = MagicMock(spec=discord.Member)
    interaction.user.id = 7000
    interaction.user.guild_permissions.manage_guild = True
    interaction.response.send_message = AsyncMock()
    interaction.response.defer = AsyncMock()
    interaction.followup = MagicMock()
    interaction.followup.send = AsyncMock()
    return interaction


async def stored_contents() -> list[str]:
    async with db.get_session_context() as session:
        repo = ChatbotMessageRepository(session)
        rows = await repo.get_recent(CHANNEL_ID, 100)
    return [row.Content for row in rows]


async def clear_channel() -> None:
    async with db.get_session_context() as session:
        repo = ChatbotMessageRepository(session)
        await repo.clear_channel(CHANNEL_ID)


@pytest.mark.asyncio
async def test_fetch_passes_the_id_range_to_history():
    """The whole point of the command: fetch a range, not the newest page.

    Without forwarding after/before the ids are ignored and the command returns the newest
    messages regardless of what the admin asked for.
    """
    await clear_channel()
    channel = RecordingChannel([make_message(5100, "one")])
    _bot, cog = build_cog(channel)
    interaction = build_interaction()

    await invoke_command(cog.history_fetch, cog, interaction, from_snowflake_id=5000, to_snowflake_id=5200)

    assert channel.calls, "history() was never called"
    call = channel.calls[0]
    assert getattr(call.get("after"), "id", None) == 5000
    assert getattr(call.get("before"), "id", None) == 5200


@pytest.mark.asyncio
async def test_fetch_stores_what_it_fetched():
    await clear_channel()
    channel = RecordingChannel(
        [make_message(5102, "third"), make_message(5101, "second"), make_message(5100, "first")]
    )
    _bot, cog = build_cog(channel)
    interaction = build_interaction()

    await invoke_command(cog.history_fetch, cog, interaction, from_snowflake_id=5000, to_snowflake_id=5200)

    assert await stored_contents() == ["first", "second", "third"]
    assert cog.buffer.count(CHANNEL_ID) == 3
    interaction.response.defer.assert_awaited_once()
    interaction.followup.send.assert_awaited_once()

    await clear_channel()


@pytest.mark.asyncio
async def test_fetch_does_not_store_the_same_message_twice():
    """Running the command twice over one range must not duplicate rows or lines."""
    await clear_channel()
    channel = RecordingChannel([make_message(5300, "repeated")])
    _bot, cog = build_cog(channel)
    interaction = build_interaction()

    await invoke_command(cog.history_fetch, cog, interaction, from_snowflake_id=5000, to_snowflake_id=5400)
    await invoke_command(cog.history_fetch, cog, interaction, from_snowflake_id=5000, to_snowflake_id=5400)

    assert await stored_contents() == ["repeated"]
    assert cog.buffer.count(CHANNEL_ID) == 1

    await clear_channel()


@pytest.mark.asyncio
async def test_fetch_skips_a_bot_that_is_not_allowed():
    """Backfilling must not turn another bot's words into the assistant's own voice."""
    await clear_channel()
    channel = RecordingChannel(
        [
            make_message(5410, "from a strange bot", author_id=9000, author_name="Other Bot", is_bot=True),
            make_message(5409, "from alice"),
        ]
    )
    _bot, cog = build_cog(channel)
    interaction = build_interaction()

    await invoke_command(cog.history_fetch, cog, interaction, from_snowflake_id=5000, to_snowflake_id=5500)

    assert await stored_contents() == ["from alice"]

    await clear_channel()


@pytest.mark.asyncio
async def test_fetch_keeps_an_unviewable_upload_visible():
    """A fetched raw file must be named, exactly as a live one would be."""
    await clear_channel()
    raw = make_message(5450, "can you see this?")
    attachment = MagicMock()
    attachment.filename = "IMG_0001.ARW"
    attachment.content_type = None
    attachment.url = "https://cdn.example/x.arw"
    raw.attachments = [attachment]
    channel = RecordingChannel([raw])
    _bot, cog = build_cog(channel)
    interaction = build_interaction()

    await invoke_command(cog.history_fetch, cog, interaction, from_snowflake_id=5000, to_snowflake_id=5500)

    contents = await stored_contents()
    assert len(contents) == 1
    assert "IMG_0001.ARW" in contents[0]

    await clear_channel()


@pytest.mark.asyncio
async def test_fetch_reports_zero_when_the_range_is_empty():
    await clear_channel()
    channel = RecordingChannel([])
    _bot, cog = build_cog(channel)
    interaction = build_interaction()

    await invoke_command(cog.history_fetch, cog, interaction, from_snowflake_id=5000, to_snowflake_id=5200)

    interaction.followup.send.assert_awaited_once()
    message = str(interaction.followup.send.call_args[0][0])
    assert "0" in message


@pytest.mark.asyncio
async def test_fetch_requires_admin():
    await clear_channel()
    channel = RecordingChannel([make_message(5500, "one")])
    _bot, cog = build_cog(channel)
    interaction = build_interaction()
    interaction.user.guild_permissions.manage_guild = False
    cog.bot.is_owner = AsyncMock(return_value=False)

    await invoke_command(cog.history_fetch, cog, interaction, from_snowflake_id=5000, to_snowflake_id=5600)

    assert channel.calls == []
    assert "server managers" in str(interaction.response.send_message.call_args[0][0]).lower()


@pytest.mark.asyncio
async def test_fetch_reports_a_forbidden_history_call():
    await clear_channel()
    bot, cog = build_cog()
    channel = MagicMock(spec=discord.TextChannel)
    channel.id = CHANNEL_ID
    channel.guild = MagicMock()
    channel.guild.id = GUILD_ID
    response = MagicMock()
    response.status = 403
    channel.history = MagicMock(side_effect=discord.Forbidden(response, "no"))
    bot.get_channel = MagicMock(return_value=channel)
    interaction = build_interaction()

    await invoke_command(cog.history_fetch, cog, interaction, from_snowflake_id=5000, to_snowflake_id=5200)

    interaction.followup.send.assert_awaited_once()
    assert interaction.followup.send.call_args.kwargs.get("ephemeral") is True


@pytest.mark.asyncio
async def test_fetch_rejects_an_inverted_range():
    """A range that cannot contain anything should say so instead of paging all history."""
    await clear_channel()
    channel = RecordingChannel([make_message(5600, "one")])
    _bot, cog = build_cog(channel)
    interaction = build_interaction()

    await invoke_command(cog.history_fetch, cog, interaction, from_snowflake_id=6000, to_snowflake_id=5000)

    assert channel.calls == []
    assert interaction.response.send_message.call_args.kwargs.get("ephemeral") is True


@pytest.mark.asyncio
async def test_collect_history_forwards_the_bounds():
    channel = RecordingChannel([make_message(5700, "one")])
    await _collect_history(channel.channel, limit=10, after=5600, before=5800)

    call = channel.calls[0]
    assert getattr(call.get("after"), "id", None) == 5600
    assert getattr(call.get("before"), "id", None) == 5800
    assert call.get("limit") == 10
    # a range is read newest-first so a long one keeps the lines nearest to now
    assert call.get("oldest_first") is False


@pytest.mark.asyncio
async def test_collect_history_without_bounds_is_unchanged():
    """The catch-up caller passes no ids and must still get the newest page."""
    channel = RecordingChannel([make_message(5800, "one")])
    await _collect_history(channel.channel, limit=25)

    call = channel.calls[0]
    assert call.get("limit") == 25
    assert "after" not in call or call.get("after") is None
    assert "before" not in call or call.get("before") is None


@pytest.mark.asyncio
async def test_the_command_answers_before_a_slow_fetch_finishes():
    """A thousand-message fetch can exceed the three second interaction window.

    The interaction must be acknowledged first, otherwise Discord rejects the reply with
    an unknown-interaction error and the admin sees nothing.
    """
    await clear_channel()
    gate = asyncio.Event()
    channel = RecordingChannel([make_message(5900, "late")])
    inner = channel.channel.history

    def _slow_history(**kwargs: object) -> AsyncIterator[MagicMock]:
        channel.calls.append(kwargs)
        return _gated_stream(gate)

    channel.channel.history = _slow_history

    async def _gated_stream(_gate: asyncio.Event) -> AsyncIterator[MagicMock]:
        await _gate.wait()
        for message in [make_message(5900, "late")]:
            yield message

    _bot, cog = build_cog(channel)
    interaction = build_interaction()
    # the real Interaction has no defer until it is called; a mock records the call
    interaction.response.defer = AsyncMock()
    interaction.followup = MagicMock()
    interaction.followup.send = AsyncMock()

    task = asyncio.create_task(
        invoke_command(cog.history_fetch, cog, interaction, from_snowflake_id=5000, to_snowflake_id=6000)
    )
    await asyncio.sleep(0)
    interaction.response.defer.assert_awaited()
    gate.set()
    await task

    assert inner is not None
    await clear_channel()
