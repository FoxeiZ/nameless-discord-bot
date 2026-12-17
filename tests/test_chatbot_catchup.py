"""Catch-up behaviour: merging what was said while the bot was down.

These live apart from ``test_chatbot_cog.py`` because its autouse fixture stubs out
hydration entirely, and catch-up is exactly the thing under test here.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import discord
import pytest
from nameless.command.chatbot.cog import ChatbotCog
from nameless.command.chatbot.models import GuildChatbotState
from nameless.command.chatbot.service import ChatbotReply
from nameless.config import NamelessChatbotConfig, NamelessChatbotHistoryConfig, NamelessConfig
from nameless.db import db
from nameless.db.migrations import upgrade_to_head
from nameless.db.models import ChatbotMessage
from nameless.db.repositories import ChatbotMessageRepository, ChatbotSettingsRepository, GuildRepository

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, AsyncIterator


CHANNEL_ID = 5150
GUILD_ID = 4242
BASE_TIME = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture(scope="module")
def catchup_db_path() -> Path:
    return Path("test_chatbot_catchup.db")


@pytest.fixture(scope="module", autouse=True)
async def setup_catchup_db(catchup_db_path: Path) -> AsyncGenerator[None, None]:
    if catchup_db_path.exists():
        catchup_db_path.unlink()
    await db.init(f"sqlite+aiosqlite:///{catchup_db_path}")
    await upgrade_to_head(f"sqlite+aiosqlite:///{catchup_db_path}")
    yield
    await db.dispose()
    if catchup_db_path.exists():
        catchup_db_path.unlink()


def make_live_message(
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
    msg.created_at = BASE_TIME + timedelta(seconds=seconds)
    msg.reference = None

    attachments = []
    for url in image_urls or []:
        attachment = MagicMock()
        attachment.url = url
        attachment.content_type = "image/png"
        attachments.append(attachment)
    msg.attachments = attachments
    msg.embeds = []
    return msg


class _Channel:
    """A text channel whose history is a fixed newest-first list."""

    def __init__(self, messages: list[MagicMock], *, gate: asyncio.Event | None = None) -> None:
        self.channel = MagicMock(spec=discord.TextChannel)
        self.channel.id = CHANNEL_ID
        self.channel.guild = MagicMock()
        self.channel.guild.id = GUILD_ID
        self._messages = messages
        self._gate = gate
        self.calls = 0

        channel = self.channel

        def _history(**kwargs: object) -> AsyncIterator[MagicMock]:
            self.calls += 1
            return self._stream()

        channel.history = _history

    async def _stream(self) -> AsyncIterator[MagicMock]:
        if self._gate is not None:
            await self._gate.wait()
        for message in self._messages:
            yield message


def _build_cog(config: NamelessConfig | None = None, *, require_opt_in: bool = False) -> tuple[MagicMock, ChatbotCog]:
    bot = MagicMock()
    bot.config = config or NamelessConfig()
    bot.config.chatbot.pacing.reply_debounce_seconds = 0.0
    bot_user = MagicMock(spec=discord.ClientUser)
    bot_user.id = 1000
    bot_user.name = "huahua"
    bot_user.display_name = "huahua"
    bot.user = bot_user
    cog = ChatbotCog(bot)
    cog._guild_cache[GUILD_ID] = GuildChatbotState(
        guild_id=GUILD_ID,
        channel_id=CHANNEL_ID,
        is_enabled=True,
        require_opt_in=require_opt_in,
    )
    return bot, cog


async def _seed_guild(*, require_opt_in: bool = False) -> None:
    async with db.get_session_context() as session:
        guild_repo = GuildRepository(session)
        await guild_repo.get_or_create(GUILD_ID)
        settings_repo = ChatbotSettingsRepository(session)
        await settings_repo.set_channel(GUILD_ID, CHANNEL_ID)
        await settings_repo.set_require_opt_in(GUILD_ID, require_opt_in)


async def _clear() -> None:
    async with db.get_session_context() as session:
        repo = ChatbotMessageRepository(session)
        await repo.clear_channel(CHANNEL_ID)


@pytest.mark.asyncio
async def test_catch_up_backfills_messages_missed_while_down():
    await _clear()
    await _seed_guild()
    live = _Channel(
        [
            make_live_message(12, "third", seconds=2),
            make_live_message(11, "second", seconds=1),
            make_live_message(10, "first", seconds=0),
        ]
    )
    bot, cog = _build_cog()
    bot.get_channel = MagicMock(return_value=live.channel)

    await cog._hydrate_channel(CHANNEL_ID)

    contents = [msg.content for msg in cog.buffer.get_cached(CHANNEL_ID)]
    assert contents == ["first", "second", "third"]


@pytest.mark.asyncio
async def test_catch_up_persists_the_backfilled_lines():
    await _clear()
    await _seed_guild()
    live = _Channel([make_live_message(21, "missed", seconds=0)])
    bot, cog = _build_cog()
    bot.get_channel = MagicMock(return_value=live.channel)

    await cog._hydrate_channel(CHANNEL_ID)

    async with db.get_session_context() as session:
        repo = ChatbotMessageRepository(session)
        rows = await repo.get_recent(CHANNEL_ID, 50)
    assert [row.Content for row in rows] == ["missed"]


@pytest.mark.asyncio
async def test_catch_up_collects_images_on_missed_lines():
    await _clear()
    await _seed_guild()
    live = _Channel([make_live_message(31, "look", image_urls=["https://cdn.example/x.png"], seconds=0)])
    bot, cog = _build_cog()
    bot.get_channel = MagicMock(return_value=live.channel)

    await cog._hydrate_channel(CHANNEL_ID)

    assert cog.buffer.get_cached(CHANNEL_ID)[0].attachment_urls == ["https://cdn.example/x.png"]


@pytest.mark.asyncio
async def test_catch_up_excludes_a_user_who_is_not_permitted():
    await _clear()
    await _seed_guild(require_opt_in=True)
    live = _Channel([make_live_message(41, "private", author_id=777, seconds=0)])
    bot, cog = _build_cog(require_opt_in=True)
    bot.get_channel = MagicMock(return_value=live.channel)

    await cog._hydrate_channel(CHANNEL_ID)

    assert cog.buffer.get_cached(CHANNEL_ID) == []


@pytest.mark.asyncio
async def test_catch_up_keeps_an_allowed_bot_as_a_user_turn_and_drops_others():
    await _clear()
    await _seed_guild()
    config = NamelessConfig(chatbot=NamelessChatbotConfig(allowed_bot_ids=[4000]))
    live = _Channel(
        [
            make_live_message(53, "from friend bot", author_id=4000, author_name="Friend Bot", is_bot=True, seconds=2),
            make_live_message(52, "from random bot", author_id=5000, author_name="Random Bot", is_bot=True, seconds=1),
            make_live_message(51, "from alice", seconds=0),
        ]
    )
    bot, cog = _build_cog(config)
    bot.get_channel = MagicMock(return_value=live.channel)

    await cog._hydrate_channel(CHANNEL_ID)

    cached = cog.buffer.get_cached(CHANNEL_ID)
    assert [msg.content for msg in cached] == ["from alice", "from friend bot"]
    friend_line = cached[1]
    assert friend_line.is_bot is False
    history = cog.buffer.get_chat_messages(CHANNEL_ID)
    assert history[-1]["role"] == "user"
    assert "Friend Bot" in str(history[-1]["content"])


@pytest.mark.asyncio
async def test_catch_up_is_skipped_when_disabled():
    await _clear()
    await _seed_guild()
    config = NamelessConfig(
        chatbot=NamelessChatbotConfig(history=NamelessChatbotHistoryConfig(catch_up_on_start=False))
    )
    live = _Channel([make_live_message(61, "missed", seconds=0)])
    bot, cog = _build_cog(config)
    bot.get_channel = MagicMock(return_value=live.channel)

    await cog._hydrate_channel(CHANNEL_ID)

    assert live.calls == 0
    assert cog.buffer.get_cached(CHANNEL_ID) == []


@pytest.mark.asyncio
async def test_catch_up_survives_a_forbidden_history_fetch():
    await _clear()
    await _seed_guild()
    async with db.get_session_context() as session:
        repo = ChatbotMessageRepository(session)
        await repo.add(
            ChatbotMessage(
                Id=71,
                ChannelId=CHANNEL_ID,
                GuildId=GUILD_ID,
                AuthorId=2000,
                AuthorName="Alice",
                Content="stored",
                Timestamp=BASE_TIME,
            )
        )

    bot, cog = _build_cog()
    channel = MagicMock(spec=discord.TextChannel)
    channel.id = CHANNEL_ID
    channel.guild = MagicMock()
    channel.guild.id = GUILD_ID

    response = MagicMock()
    response.status = 403
    channel.history = MagicMock(side_effect=discord.Forbidden(response, "no"))
    bot.get_channel = MagicMock(return_value=channel)

    await cog._hydrate_channel(CHANNEL_ID)

    # the stored row is still there; only the catch-up was lost
    assert [msg.content for msg in cog.buffer.get_cached(CHANNEL_ID)] == ["stored"]


@pytest.mark.asyncio
async def test_catch_up_does_not_refill_after_a_reset():
    await _clear()
    await _seed_guild()
    live = _Channel([make_live_message(81, "before reset", seconds=0)])
    bot, cog = _build_cog()
    bot.get_channel = MagicMock(return_value=live.channel)

    await cog._hydrate_channel(CHANNEL_ID)
    assert cog.buffer.count(CHANNEL_ID) == 1

    await cog._clear_channel_history(CHANNEL_ID)

    # a new message must not silently pull the wiped conversation back from Discord
    await cog._hydrate_channel(CHANNEL_ID)
    assert cog.buffer.get_cached(CHANNEL_ID) == []


@pytest.mark.asyncio
async def test_two_concurrent_hydrates_share_one_fetch():
    """A second message during a slow load waits for it instead of fetching again."""
    await _clear()
    await _seed_guild()
    gate = asyncio.Event()
    live = _Channel([make_live_message(91, "one", seconds=0)], gate=gate)
    bot, cog = _build_cog()
    bot.get_channel = MagicMock(return_value=live.channel)

    first = asyncio.create_task(cog._hydrate_channel(CHANNEL_ID))
    await asyncio.sleep(0)
    second = asyncio.create_task(cog._hydrate_channel(CHANNEL_ID))
    await asyncio.sleep(0)

    gate.set()
    await asyncio.gather(first, second)

    assert live.calls == 1
    assert cog.buffer.count(CHANNEL_ID) == 1


@pytest.mark.asyncio
async def test_a_trigger_already_in_the_fetched_history_still_gets_a_reply():
    """Dedupe must not turn the trigger into a no-op.

    When catch-up fetches a message that is also being handled by on_message, add_message
    finds it already buffered. Returning an existing line (not None) is what keeps the
    reply alive; returning None here would silently drop every reply on the first message
    after a restart in a quiet channel.
    """
    await _clear()
    await _seed_guild()
    trigger_id = 111
    live = _Channel([make_live_message(trigger_id, "<@1000> hello", seconds=0)])
    bot, cog = _build_cog()
    bot.get_channel = MagicMock(return_value=live.channel)
    cog._user_privacy_cache[2000] = True

    trigger = make_live_message(trigger_id, "<@1000> hello", seconds=0)
    trigger.mentions = [bot.user]

    captured: list[dict[str, object]] = []
    sent = asyncio.Event()

    async def _capture(history: list[dict[str, object]], *args: object, **kwargs: object) -> ChatbotReply:
        captured.extend(history)
        sent.set()
        return ChatbotReply(text="hi")

    cog.service.generate_response = _capture  # type: ignore[method-assign]

    await cog._hydrate_channel(CHANNEL_ID)
    await cog.on_message(trigger)
    await asyncio.wait_for(sent.wait(), timeout=5)

    assert cog.buffer.count(CHANNEL_ID) == 1
    assert "hello" in "\n".join(str(turn["content"]) for turn in captured)


@pytest.mark.asyncio
async def test_a_reply_scheduled_during_hydration_sees_the_backfilled_lines():
    """The regression for replying against a partial buffer.

    A slow catch-up is in flight when a live message arrives and triggers a reply. The
    trigger waits for the hydrate, so the reply's history holds both the backfilled line
    and the new trigger instead of only the trigger.
    """
    await _clear()
    await _seed_guild()
    gate = asyncio.Event()
    live = _Channel([make_live_message(101, "said while down", seconds=0)], gate=gate)
    bot, cog = _build_cog()
    bot.get_channel = MagicMock(return_value=live.channel)
    cog._user_privacy_cache[2000] = True

    trigger = make_live_message(102, "<@1000> hello", seconds=1)
    trigger.mentions = [bot.user]

    captured: list[dict[str, object]] = []
    sent = asyncio.Event()

    async def _capture(history: list[dict[str, object]], *args: object, **kwargs: object) -> ChatbotReply:
        captured.extend(history)
        sent.set()
        return ChatbotReply(text="hi")

    cog.service.generate_response = _capture  # type: ignore[method-assign]

    hydration = asyncio.create_task(cog._hydrate_channel(CHANNEL_ID))
    await asyncio.sleep(0)

    trigger_task = asyncio.create_task(cog.on_message(trigger))
    await asyncio.sleep(0)

    gate.set()
    await hydration
    await trigger_task
    await asyncio.wait_for(sent.wait(), timeout=5)

    text = "\n".join(str(turn["content"]) for turn in captured)
    assert "said while down" in text
    assert "hello" in text
