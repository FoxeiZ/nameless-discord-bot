from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast, override

import discord
from discord import app_commands
from discord.ext import commands
from discord.http import Route

from nameless.command.chatbot.buffer import ChannelChatBuffer, with_referenced_turn
from nameless.command.chatbot.models import IMAGE_PLACEHOLDER, CachedMessage, GuildChatbotState
from nameless.command.chatbot.service import ChatbotService
from nameless.command.chatbot.tools import ToolContext
from nameless.db import db
from nameless.db.models import ChatbotMessage
from nameless.db.repositories import (
    ChatbotMessageRepository,
    ChatbotSettingsRepository,
    ChatbotUserPrivacyRepository,
    GuildRepository,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from datetime import datetime

    from nameless.command.chatbot.models import ChatTurn, ContentPart
    from nameless.config import NamelessConfig
    from nameless.nameless import Nameless

logger = logging.getLogger(__name__)

__all__ = ["ChatbotCog"]

_NO_PERMISSION_MSG = "Only server managers or bot owner can configure this."

# pause between the separate messages of one burst reply, so they do not read as a wall
_PART_GAP_SECONDS = 0.4

# a link preview normally arrives in a later message update, which the cog listens for;
# this refetch is a backstop for an update that never reached us, e.g. across a reconnect
_EMBED_REFRESH_DELAY = 2.0
_URL_RE = re.compile(r"https?://", re.IGNORECASE)

# the first message after a restart waits for catch-up, so the fetch must not hang the
# listener; on timeout the buffer keeps the persisted rows only
_CATCH_UP_TIMEOUT = 10.0


@dataclass(slots=True)
class _PendingReply:
    """One debounced trigger waiting for the channel to go quiet."""

    message: discord.Message
    guild_id: int
    deadline: float
    expires_at: float


class ChatbotCog(commands.Cog):
    chatbot_group = app_commands.Group(
        name="chatbot",
        description="Chatbot management and configuration",
        guild_only=True,
    )
    channel_group = app_commands.Group(
        name="channel",
        description="Chatbot channel configuration",
        parent=chatbot_group,
    )
    nickname_group = app_commands.Group(
        name="nickname",
        description="Chatbot trigger nickname configuration",
        parent=chatbot_group,
    )
    chime_group = app_commands.Group(
        name="chime",
        description="Words that raise the chance to chime into ambient chatter",
        parent=chatbot_group,
    )
    privacy_group = app_commands.Group(
        name="privacy",
        description="Chatbot privacy and opt-in settings",
        parent=chatbot_group,
    )
    history_group = app_commands.Group(
        name="history",
        description="Chatbot conversation history management",
        parent=chatbot_group,
    )

    def __init__(self, bot: Nameless) -> None:
        self.bot: Nameless = bot
        self.config: NamelessConfig = bot.config
        chatbot_cfg = bot.config.chatbot
        self.buffer = ChannelChatBuffer(
            max_messages=chatbot_cfg.history.history_limit,
            prefixes=bot.config.command.prefixes,
            collect_attachments=chatbot_cfg.vision.vision,
            allowed_bot_ids=chatbot_cfg.allowed_bot_ids,
        )
        self.service = ChatbotService(
            config=chatbot_cfg,
            url_refresher=self._refresh_attachment_url,
        )
        self._guild_cache: dict[int, GuildChatbotState] = {}
        self._last_unsolicited_reply: dict[int, float] = {}
        self._active_sessions: dict[int, tuple[int, float]] = {}
        self._user_privacy_cache: dict[int, bool | None] = {}
        self._hydrate_tasks: dict[int, asyncio.Task[None]] = {}
        self._skip_catch_up: set[int] = set()
        self._channel_locks: dict[int, asyncio.Lock] = {}
        self._pending_replies: dict[int, _PendingReply] = {}
        self._reply_workers: dict[int, asyncio.Task[None]] = {}
        self._embed_refresh_tasks: dict[int, asyncio.Task[None]] = {}

    @override
    async def cog_unload(self) -> None:
        workers = self._cancel_all_pending_replies()
        workers.extend(self._cancel_embed_refreshes())
        workers.extend(self._cancel_hydrations())
        if workers:
            await asyncio.gather(*workers, return_exceptions=True)
        if hasattr(self, "service"):
            await self.service.close()

    async def _refresh_attachment_url(self, url: str) -> str | None:
        """Refresh an expired Discord attachment signature via the REST API."""
        try:
            route = Route("POST", "/attachments/refresh-urls")
            payload = {"attachment_urls": [url]}
            raw_data: object = await self.bot.http.request(route, json=payload)
            if isinstance(raw_data, dict):
                data = cast("dict[str, object]", raw_data)
                refreshed_urls = data.get("refreshed_urls")
                if isinstance(refreshed_urls, list) and refreshed_urls:
                    urls_list = cast("list[object]", refreshed_urls)
                    first = urls_list[0]
                    if isinstance(first, dict):
                        first_dict = cast("dict[str, object]", first)
                        refreshed = first_dict.get("refreshed")
                        if isinstance(refreshed, str) and refreshed:
                            return refreshed
        except Exception as exc:
            logger.warning("Failed to refresh Discord attachment url %s: %s", url, exc)
        return None

    async def _hydrate_channel(self, channel_id: int) -> None:
        """Load persisted history into the buffer once per process per channel.

        Every caller awaits the same task, so a second message that arrives while the
        first is still loading waits for a settled buffer instead of reading a partial one.
        """
        existing = self._hydrate_tasks.get(channel_id)
        if existing is not None:
            # a hydrate cancelled by /chatbot history reset is deliberate, not a failure
            await asyncio.gather(asyncio.shield(existing), return_exceptions=True)
            return
        if not self.config.chatbot.history.persist_history:
            return

        task = asyncio.create_task(self._load_channel_history(channel_id))
        self._hydrate_tasks[channel_id] = task
        try:
            await asyncio.shield(task)
        except Exception:
            self._hydrate_tasks.pop(channel_id, None)
            raise

    def _cancel_hydrations(self) -> list[asyncio.Task[None]]:
        tasks = [*self._hydrate_tasks.values()]
        self._hydrate_tasks.clear()
        for task in tasks:
            if not task.done():
                task.cancel()
        return tasks

    async def _load_channel_history(self, channel_id: int) -> None:
        """Seed the buffer from stored rows, then catch up on what was missed."""
        async with db.get_session_context() as session:
            repo = ChatbotMessageRepository(session)
            rows = await repo.get_recent(channel_id, self.config.chatbot.history.history_limit)

        if rows:
            self.buffer.hydrate(channel_id, [self._row_to_cached(row) for row in rows])
            logger.debug("Hydrated %d persisted chatbot messages for channel %s", len(rows), channel_id)

        if self.config.chatbot.history.catch_up_on_start and channel_id not in self._skip_catch_up:
            await self._catch_up_channel(channel_id)

    async def _catch_up_channel(self, channel_id: int) -> None:
        """Fetch recent channel history so lines sent while the bot was down are not lost.

        The newest messages are fetched, not the oldest after an anchor, so a long outage
        cannot backfill stale lines. Lines are filtered the same way ``on_message`` filters
        a live message, and none of them can trigger a reply.
        """
        if not self.config.chatbot.history.persist_history:
            return

        channel = self.bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except discord.HTTPException:
                logger.debug("Could not resolve channel %s for catch-up", channel_id)
                return
        if not isinstance(channel, discord.TextChannel):
            return

        state = await self._get_or_load_guild_state(channel.guild.id)
        try:
            fetched = await asyncio.wait_for(
                _collect_history(channel, self.config.chatbot.history.history_limit),
                timeout=_CATCH_UP_TIMEOUT,
            )
        except (TimeoutError, discord.HTTPException):
            logger.warning("Could not fetch history for channel %s during catch-up", channel_id, exc_info=True)
            return

        backfilled = await self._describe_history(reversed(fetched), state)

        added = self.buffer.merge_messages(channel_id, backfilled)
        logger.debug("Catch-up for channel %s added %d line(s)", channel_id, added)

        if added:
            for described in backfilled:
                await self._persist_message(described, channel_id, channel.guild.id)

    async def _describe_history(
        self, fetched: Iterable[discord.Message], state: GuildChatbotState
    ) -> list[CachedMessage]:
        """Turn fetched messages into cacheable lines, applying the live-message filters.

        A backfill bypasses ``on_message``, so the same rules are applied here: an unlisted
        bot is dropped, a privacy-excluded author is dropped, and a command-looking line is
        dropped by ``describe_message``. Order is preserved as given.
        """
        allowed_bots = self.config.chatbot.allowed_bot_ids
        described_lines: list[CachedMessage] = []
        for msg in fetched:
            if msg.author.bot:
                if msg.author.id not in allowed_bots:
                    continue
            elif not await self._is_user_permitted(msg.author.id, state):
                continue

            described = self.buffer.describe_message(msg)
            if described is not None:
                described_lines.append(described)
        return described_lines

    @staticmethod
    def _row_to_cached(row: ChatbotMessage) -> CachedMessage:
        # a persisted row always has its id; a None here means the row was never flushed
        if row.Id is None:
            raise ValueError("persisted chatbot message has no Id")
        return CachedMessage(
            message_id=row.Id,
            author_id=row.AuthorId,
            author_name=row.AuthorName,
            content=row.Content,
            timestamp=row.Timestamp,
            reply_to_name=row.ReplyToName,
            reply_to_message_id=row.ReplyToMessageId,
            is_bot=row.IsBot,
            attachment_urls=[url for url in row.AttachmentUrls.split("\n") if url],
        )

    @staticmethod
    def _cached_to_row(cached: CachedMessage, channel_id: int, guild_id: int) -> ChatbotMessage:
        return ChatbotMessage(
            Id=cached.message_id,
            ChannelId=channel_id,
            GuildId=guild_id,
            AuthorId=cached.author_id,
            AuthorName=cached.author_name,
            Content=cached.content,
            IsBot=cached.is_bot,
            ReplyToName=cached.reply_to_name,
            ReplyToMessageId=cached.reply_to_message_id,
            AttachmentUrls="\n".join(cached.attachment_urls),
            Timestamp=cached.timestamp,
        )

    async def _persist_message(self, cached: CachedMessage, channel_id: int, guild_id: int) -> None:
        """Write a buffered line to the database and bound the per-channel store."""
        if not self.config.chatbot.history.persist_history or cached.message_id == 0:
            return

        async with db.get_session_context() as session:
            repo = ChatbotMessageRepository(session)
            await repo.add(self._cached_to_row(cached, channel_id, guild_id))
            await repo.prune(channel_id, self.config.chatbot.history.history_store_limit)

    async def _is_admin_or_owner(self, interaction: discord.Interaction) -> bool:
        if await self.bot.is_owner(interaction.user):
            return True
        if isinstance(interaction.user, discord.Member):
            return interaction.user.guild_permissions.manage_guild
        return False

    async def _get_or_load_guild_state(self, guild_id: int) -> GuildChatbotState:
        cached = self._guild_cache.get(guild_id)
        if cached is not None:
            return cached

        async with db.get_session_context() as session:
            guild_repo = GuildRepository(session)
            await guild_repo.get_or_create(guild_id)

            chatbot_repo = ChatbotSettingsRepository(session)
            settings = await chatbot_repo.get_by_guild_id(guild_id)
            if settings is None:
                default_names = list(self.config.chatbot.default_trigger_names)
                state = GuildChatbotState(
                    guild_id=guild_id,
                    channel_id=0,
                    trigger_names=default_names,
                    is_enabled=False,
                    require_opt_in=False,
                )
            else:
                names = [name.strip() for name in settings.TriggerNames.split(",") if name.strip()]
                state = GuildChatbotState(
                    guild_id=guild_id,
                    channel_id=settings.ChannelId,
                    trigger_names=names or list(self.config.chatbot.default_trigger_names),
                    chime_words=_parse_chime_words(settings.ChimeWords),
                    is_enabled=settings.IsEnabled and settings.ChannelId > 0,
                    require_opt_in=settings.RequireOptIn,
                )

        self._guild_cache[guild_id] = state
        return state

    async def _get_or_load_user_privacy(self, user_id: int) -> bool | None:
        if user_id in self._user_privacy_cache:
            return self._user_privacy_cache[user_id]

        async with db.get_session_context() as session:
            privacy_repo = ChatbotUserPrivacyRepository(session)
            record = await privacy_repo.get_by_user_id(user_id)
            val = record.IsOptedIn if record is not None else None

        self._user_privacy_cache[user_id] = val
        return val

    async def _is_user_permitted(self, user_id: int, state: GuildChatbotState) -> bool:
        pref = await self._get_or_load_user_privacy(user_id)
        if pref is True:
            return True
        if pref is False:
            return False
        return not state.require_opt_in

    @channel_group.command(name="set", description="Set the single channel where the chatbot is active")
    @app_commands.describe(channel="Text channel for the chatbot to monitor and chat in")
    async def channel_set(self, interaction: discord.Interaction, channel: discord.TextChannel) -> None:
        if not await self._is_admin_or_owner(interaction):
            await interaction.response.send_message(_NO_PERMISSION_MSG, ephemeral=True)
            return

        assert interaction.guild_id is not None
        guild_id = interaction.guild_id

        async with db.get_session_context() as session:
            guild_repo = GuildRepository(session)
            await guild_repo.get_or_create(guild_id)

            chatbot_repo = ChatbotSettingsRepository(session)
            await chatbot_repo.set_channel(guild_id, channel.id)

        state = await self._get_or_load_guild_state(guild_id)
        state.channel_id = channel.id
        state.is_enabled = True

        await interaction.response.send_message(
            f"Chatbot active channel set to {channel.mention}.",
            ephemeral=False,
        )

    @channel_group.command(name="disable", description="Disable the chatbot in this server")
    async def channel_disable(self, interaction: discord.Interaction) -> None:
        if not await self._is_admin_or_owner(interaction):
            await interaction.response.send_message(_NO_PERMISSION_MSG, ephemeral=True)
            return

        assert interaction.guild_id is not None
        guild_id = interaction.guild_id

        async with db.get_session_context() as session:
            guild_repo = GuildRepository(session)
            await guild_repo.get_or_create(guild_id)

            chatbot_repo = ChatbotSettingsRepository(session)
            await chatbot_repo.disable_channel(guild_id)

        state = await self._get_or_load_guild_state(guild_id)
        state.channel_id = 0
        state.is_enabled = False

        await interaction.response.send_message("Chatbot has been disabled for this server.", ephemeral=False)

    @nickname_group.command(name="add", description="Add a trigger nickname for the chatbot")
    @app_commands.describe(nickname="Nickname word to trigger the chatbot")
    async def nickname_add(self, interaction: discord.Interaction, nickname: str) -> None:
        if not await self._is_admin_or_owner(interaction):
            await interaction.response.send_message(_NO_PERMISSION_MSG, ephemeral=True)
            return

        assert interaction.guild_id is not None
        guild_id = interaction.guild_id
        clean_name = nickname.strip().lower()
        if not clean_name:
            await interaction.response.send_message("Invalid nickname.", ephemeral=True)
            return

        state = await self._get_or_load_guild_state(guild_id)
        if clean_name not in [n.lower() for n in state.trigger_names]:
            state.trigger_names.append(clean_name)

        async with db.get_session_context() as session:
            guild_repo = GuildRepository(session)
            await guild_repo.get_or_create(guild_id)

            chatbot_repo = ChatbotSettingsRepository(session)
            await chatbot_repo.set_trigger_names(guild_id, state.trigger_names)

        await interaction.response.send_message(f"Added '{clean_name}' to trigger nicknames.", ephemeral=False)

    @nickname_group.command(name="remove", description="Remove a trigger nickname from the chatbot")
    @app_commands.describe(nickname="Nickname word to remove")
    async def nickname_remove(self, interaction: discord.Interaction, nickname: str) -> None:
        if not await self._is_admin_or_owner(interaction):
            await interaction.response.send_message(_NO_PERMISSION_MSG, ephemeral=True)
            return

        assert interaction.guild_id is not None
        guild_id = interaction.guild_id
        clean_name = nickname.strip().lower()

        state = await self._get_or_load_guild_state(guild_id)
        updated_names = [n for n in state.trigger_names if n.lower() != clean_name]
        state.trigger_names = updated_names

        async with db.get_session_context() as session:
            guild_repo = GuildRepository(session)
            await guild_repo.get_or_create(guild_id)

            chatbot_repo = ChatbotSettingsRepository(session)
            await chatbot_repo.set_trigger_names(guild_id, state.trigger_names)

        await interaction.response.send_message(f"Removed '{clean_name}' from trigger nicknames.", ephemeral=False)

    @chime_group.command(name="add", description="Add or update a word that raises the ambient chime chance")
    @app_commands.describe(word="Word or short phrase to watch for", points="Weight from 1 to 100")
    async def chime_add(self, interaction: discord.Interaction, word: str, points: int) -> None:
        if not await self._is_admin_or_owner(interaction):
            await interaction.response.send_message(_NO_PERMISSION_MSG, ephemeral=True)
            return

        assert interaction.guild_id is not None
        guild_id = interaction.guild_id
        clean_word = _normalize_chime_word(word)
        if len(clean_word) < 2:
            await interaction.response.send_message("Use a word of at least two characters.", ephemeral=True)
            return
        if not 1 <= points <= 100:
            await interaction.response.send_message("Points must be between 1 and 100.", ephemeral=True)
            return

        state = await self._get_or_load_guild_state(guild_id)
        updated = dict(state.chime_words)
        updated[clean_word] = points

        async with db.get_session_context() as session:
            guild_repo = GuildRepository(session)
            await guild_repo.get_or_create(guild_id)

            chatbot_repo = ChatbotSettingsRepository(session)
            await chatbot_repo.set_chime_words(guild_id, updated)

        state.chime_words = updated
        chance = self._chime_chance(clean_word, state)
        await interaction.response.send_message(
            f"Chime word `{clean_word}` set to {points} point(s); a message containing it now "
            f"has a {chance:.0%} ambient chance.",
            ephemeral=False,
        )

    @chime_group.command(name="remove", description="Remove a chime word")
    @app_commands.describe(word="Word or short phrase to remove")
    async def chime_remove(self, interaction: discord.Interaction, word: str) -> None:
        if not await self._is_admin_or_owner(interaction):
            await interaction.response.send_message(_NO_PERMISSION_MSG, ephemeral=True)
            return

        assert interaction.guild_id is not None
        guild_id = interaction.guild_id
        clean_word = _normalize_chime_word(word)

        state = await self._get_or_load_guild_state(guild_id)
        if clean_word not in state.chime_words:
            await interaction.response.send_message(f"`{clean_word}` is not a chime word.", ephemeral=True)
            return

        updated = dict(state.chime_words)
        del updated[clean_word]

        async with db.get_session_context() as session:
            guild_repo = GuildRepository(session)
            await guild_repo.get_or_create(guild_id)

            chatbot_repo = ChatbotSettingsRepository(session)
            await chatbot_repo.set_chime_words(guild_id, updated)

        state.chime_words = updated
        await interaction.response.send_message(f"Removed `{clean_word}` from chime words.", ephemeral=False)

    @chime_group.command(name="list", description="Show chime words and their ambient chance")
    async def chime_list(self, interaction: discord.Interaction) -> None:
        if not await self._is_admin_or_owner(interaction):
            await interaction.response.send_message(_NO_PERMISSION_MSG, ephemeral=True)
            return

        assert interaction.guild_id is not None
        state = await self._get_or_load_guild_state(interaction.guild_id)
        base = self.config.chatbot.chime.chime_in_chance
        cap = self.config.chatbot.chime.chime_max_chance

        if not state.chime_words:
            await interaction.response.send_message(
                f"No chime words configured. Base chance {base:.0%}, cap {cap:.0%}.",
                ephemeral=True,
            )
            return

        lines = [
            f"`{word}`: {points} pts -> {self._chime_chance(word, state):.0%}"
            for word, points in sorted(state.chime_words.items())
        ]
        await interaction.response.send_message(
            f"Base chance {base:.0%}, cap {cap:.0%}.\n" + "\n".join(lines),
            ephemeral=True,
        )

    @chatbot_group.command(name="status", description="Show current chatbot channel and trigger nicknames")
    async def status(self, interaction: discord.Interaction) -> None:
        assert interaction.guild_id is not None
        guild_id = interaction.guild_id
        state = await self._get_or_load_guild_state(guild_id)

        channel_text = f"<#{state.channel_id}>" if state.channel_id > 0 else "None (disabled)"
        nicknames_text = ", ".join(f"`{n}`" for n in state.trigger_names) if state.trigger_names else "None"

        embed = discord.Embed(
            title="Chatbot Server Status",
            color=discord.Color.blue() if state.is_enabled else discord.Color.greyple(),
        )
        embed.add_field(name="Active Channel", value=channel_text, inline=False)
        embed.add_field(name="Enabled", value=str(state.is_enabled), inline=True)
        embed.add_field(name="Require Opt-In", value=str(state.require_opt_in), inline=True)
        embed.add_field(name="Trigger Nicknames", value=nicknames_text, inline=False)

        await interaction.response.send_message(embed=embed, ephemeral=True)

    @privacy_group.command(name="opt_in", description="Opt in to having your messages included in chatbot context")
    async def privacy_opt_in(self, interaction: discord.Interaction) -> None:
        user_id = interaction.user.id
        async with db.get_session_context() as session:
            privacy_repo = ChatbotUserPrivacyRepository(session)
            await privacy_repo.set_user_opt_in(user_id, is_opted_in=True)

        self._user_privacy_cache[user_id] = True
        await interaction.response.send_message(
            "You have opted in to having your messages processed by the chatbot.",
            ephemeral=True,
        )

    @privacy_group.command(name="opt_out", description="Opt out from having your messages sent to the chatbot")
    async def privacy_opt_out(self, interaction: discord.Interaction) -> None:
        user_id = interaction.user.id
        async with db.get_session_context() as session:
            privacy_repo = ChatbotUserPrivacyRepository(session)
            await privacy_repo.set_user_opt_in(user_id, is_opted_in=False)

            message_repo = ChatbotMessageRepository(session)
            await message_repo.clear_user(user_id)

        self._user_privacy_cache[user_id] = False
        self._drop_user_from_buffer(user_id)
        await interaction.response.send_message(
            "You have opted out. Your stored messages were removed and new ones will never be sent to the chatbot.",
            ephemeral=True,
        )

    def _drop_user_from_buffer(self, user_id: int) -> None:
        for channel_id in list(self._hydrate_tasks):
            self.buffer.remove_user(channel_id, user_id)

    async def _clear_channel_history(self, channel_id: int) -> int:
        """Drop a channel's in-memory buffer and stored rows. Returns rows removed."""
        self.buffer.reset(channel_id)
        task = self._hydrate_tasks.pop(channel_id, None)
        if task is not None and not task.done():
            task.cancel()
        # a reset is deliberate: the next message must not refill memory from Discord
        self._skip_catch_up.add(channel_id)
        self._active_sessions.pop(channel_id, None)
        self._last_unsolicited_reply.pop(channel_id, None)
        self._cancel_pending_reply(channel_id)

        async with db.get_session_context() as session:
            repo = ChatbotMessageRepository(session)
            return await repo.clear_channel(channel_id)

    @history_group.command(name="reset", description="Wipe the chatbot's conversation memory for this server")
    async def history_reset(self, interaction: discord.Interaction) -> None:
        if not await self._is_admin_or_owner(interaction):
            await interaction.response.send_message(_NO_PERMISSION_MSG, ephemeral=True)
            return

        assert interaction.guild_id is not None
        guild_id = interaction.guild_id
        state = await self._get_or_load_guild_state(guild_id)

        if state.channel_id <= 0:
            await interaction.response.send_message(
                "No active chatbot channel is configured for this server.",
                ephemeral=True,
            )
            return

        memory_lines = self.buffer.count(state.channel_id)
        removed_rows = await self._clear_channel_history(state.channel_id)

        logger.info(
            "Chatbot history reset for channel %s by %s: %d rows, %d buffered lines",
            state.channel_id,
            interaction.user.id,
            removed_rows,
            memory_lines,
        )
        await interaction.response.send_message(
            f"Chatbot memory cleared for <#{state.channel_id}>: "
            f"{removed_rows} stored message(s) and {memory_lines} buffered line(s) removed.",
            ephemeral=False,
        )

    @history_group.command(name="reset_all", description="Wipe the chatbot's conversation memory for every channel")
    async def history_reset_all(self, interaction: discord.Interaction) -> None:
        if not await self._is_admin_or_owner(interaction):
            await interaction.response.send_message(_NO_PERMISSION_MSG, ephemeral=True)
            return

        cleared = self.buffer.channel_ids() | set(self._hydrate_tasks)
        memory_lines = self.buffer.reset_all()
        self._skip_catch_up |= cleared
        self._hydrate_tasks.clear()
        self._active_sessions.clear()
        self._last_unsolicited_reply.clear()
        self._cancel_all_pending_replies()

        async with db.get_session_context() as session:
            repo = ChatbotMessageRepository(session)
            removed_rows = await repo.clear_all()

        logger.info(
            "Chatbot history reset for all channels by %s: %d rows, %d buffered lines",
            interaction.user.id,
            removed_rows,
            memory_lines,
        )
        await interaction.response.send_message(
            f"Chatbot memory cleared for all channels: "
            f"{removed_rows} stored message(s) and {memory_lines} buffered line(s) removed.",
            ephemeral=False,
        )

    @privacy_group.command(name="status", description="Check your personal chatbot privacy status and server policy")
    async def privacy_status(self, interaction: discord.Interaction) -> None:
        assert interaction.guild_id is not None
        guild_id = interaction.guild_id
        user_id = interaction.user.id

        state = await self._get_or_load_guild_state(guild_id)
        pref = await self._get_or_load_user_privacy(user_id)

        if pref is True:
            user_status_text = "Opted In (Personal Choice)"
        elif pref is False:
            user_status_text = "Opted Out (Personal Choice)"
        else:
            user_status_text = "Not Set (Inheriting Server Default)"

        server_policy_text = "Strict Opt-In Required" if state.require_opt_in else "Standard (Opt-Out Model)"
        effective = await self._is_user_permitted(user_id, state)
        effective_text = "Allowed" if effective else "Excluded"

        embed = discord.Embed(
            title="Chatbot Privacy Status",
            color=discord.Color.green() if effective else discord.Color.orange(),
        )
        embed.add_field(name="Your Setting", value=user_status_text, inline=True)
        embed.add_field(name="Server Policy", value=server_policy_text, inline=True)
        embed.add_field(name="Effective Status", value=effective_text, inline=False)

        await interaction.response.send_message(embed=embed, ephemeral=True)

    @privacy_group.command(name="mode", description="Configure whether server requires explicit opt-in for chatbot")
    @app_commands.describe(require_opt_in="True if members must explicitly opt-in; False for opt-out model")
    async def privacy_mode(self, interaction: discord.Interaction, require_opt_in: bool) -> None:
        if not await self._is_admin_or_owner(interaction):
            await interaction.response.send_message(_NO_PERMISSION_MSG, ephemeral=True)
            return

        assert interaction.guild_id is not None
        guild_id = interaction.guild_id

        async with db.get_session_context() as session:
            guild_repo = GuildRepository(session)
            await guild_repo.get_or_create(guild_id)

            chatbot_repo = ChatbotSettingsRepository(session)
            await chatbot_repo.set_require_opt_in(guild_id, require_opt_in)

        state = await self._get_or_load_guild_state(guild_id)
        state.require_opt_in = require_opt_in

        mode_desc = (
            "Strict Opt-In (members must run `/chatbot privacy opt_in`)"
            if require_opt_in
            else "Standard Opt-Out (all channel messages included by default)"
        )
        await interaction.response.send_message(
            f"Chatbot privacy policy updated: {mode_desc}.",
            ephemeral=False,
        )

    @history_group.command(name="preview", description="Show the context the chatbot would send right now")
    async def history_preview(self, interaction: discord.Interaction) -> None:
        if not await self._is_admin_or_owner(interaction):
            await interaction.response.send_message(_NO_PERMISSION_MSG, ephemeral=True)
            return

        assert interaction.guild_id is not None
        state = await self._get_or_load_guild_state(interaction.guild_id)
        if state.channel_id <= 0:
            await interaction.response.send_message(
                "No active chatbot channel is configured for this server.",
                ephemeral=True,
            )
            return

        await self._hydrate_channel(state.channel_id)
        history = self.buffer.get_chat_messages(state.channel_id)
        stored = await self._count_stored_messages(state.channel_id)
        size_lookup = self.service.cached_image_size
        stats = _context_stats(history, size_lookup)

        embed = discord.Embed(
            title="Chatbot Context Preview",
            color=discord.Color.blue(),
            description=_format_context_preview(history, size_lookup),
        )
        embed.add_field(name="Channel", value=f"<#{state.channel_id}>", inline=True)
        embed.add_field(name="Buffered Lines", value=str(self.buffer.count(state.channel_id)), inline=True)
        embed.add_field(name="Stored Rows", value=str(stored), inline=True)
        embed.add_field(name="Images", value=f"{stats.embedded} embedded, {stats.collapsed} collapsed", inline=True)
        embed.add_field(name="Payload", value=_payload_note(stats), inline=True)
        embed.set_footer(text=_PREVIEW_LEGEND)

        await interaction.response.send_message(embed=embed, ephemeral=True)

    @history_group.command(
        name="fetch", description="Get messages from the active channel, useful after a context reset"
    )
    async def history_fetch(
        self, interaction: discord.Interaction, from_snowflake_id: int, to_snowflake_id: int
    ) -> None:
        if not await self._is_admin_or_owner(interaction):
            await interaction.response.send_message(_NO_PERMISSION_MSG, ephemeral=True)
            return

        if from_snowflake_id >= to_snowflake_id:
            await interaction.response.send_message(
                "The start id must be older (smaller) than the end id.",
                ephemeral=True,
            )
            return

        assert interaction.guild_id is not None
        guild_id = interaction.guild_id
        state = await self._get_or_load_guild_state(guild_id)
        if state.channel_id <= 0:
            await interaction.response.send_message(
                "No active chatbot channel is configured for this server.",
                ephemeral=True,
            )
            return

        # a thousand-message fetch outlives the three second interaction window, so the
        # webhook is the only way to report the result
        await interaction.response.defer(ephemeral=False, thinking=True)

        channel = self.bot.get_channel(state.channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(state.channel_id)
            except discord.HTTPException:
                await interaction.followup.send(f"Could not resolve channel <#{state.channel_id}>.", ephemeral=True)
                return
        if not isinstance(channel, discord.TextChannel):
            await interaction.followup.send(f"Channel <#{state.channel_id}> is not a text channel.", ephemeral=True)
            return

        try:
            fetched = await _collect_history(
                channel,
                limit=self.buffer.max_messages,
                after=from_snowflake_id,
                before=to_snowflake_id,
            )
        except discord.HTTPException:
            await interaction.followup.send(
                f"Could not fetch history for channel <#{state.channel_id}>.",
                ephemeral=True,
            )
            return

        described = await self._describe_history(fetched, state)
        added = self.buffer.merge_messages(state.channel_id, described)
        for line in described:
            await self._persist_message(line, state.channel_id, guild_id)

        logger.info(
            "History fetch in channel %s by %s: %d message(s) read, %d line(s) new",
            state.channel_id,
            interaction.user.id,
            len(described),
            added,
        )
        await interaction.followup.send(
            f"Fetched {len(described)} message(s) from <#{state.channel_id}>, {added} new to context."
        )

    async def _count_stored_messages(self, channel_id: int) -> int:
        async with db.get_session_context() as session:
            repo = ChatbotMessageRepository(session)
            return await repo.count_channel(channel_id)

    def _chime_chance(self, content_lower: str, state: GuildChatbotState) -> float:
        """Ambient chance: base plus matched chime words, capped by ``chime_max_chance``."""
        base = min(1.0, max(0.0, self.config.chatbot.chime.chime_in_chance))
        if not state.chime_words:
            return base

        points = sum(
            weight for word, weight in state.chime_words.items() if re.search(rf"\b{re.escape(word)}\b", content_lower)
        )
        ceiling = max(base, self.config.chatbot.chime.chime_max_chance)
        return min(ceiling, base + points / 100)

    @staticmethod
    def _replies_to_bot(message: discord.Message, bot_user: discord.ClientUser) -> bool:
        """Whether the message is a Discord reply to one of the bot's messages."""
        reference = message.reference
        if reference is None:
            return False
        resolved = reference.resolved
        return isinstance(resolved, discord.Message) and resolved.author.id == bot_user.id

    def _addresses_bot(self, message: discord.Message) -> bool:
        """Whether the message deterministically targets the bot.

        Covers a mention, a reply to the bot, and the bot's own names. Configured
        trigger names are left out because they respond on a roll; a message that only
        matched one is treated as ambient when choosing a reply target.
        """
        bot_user = self.bot.user
        if bot_user is None:
            return False
        if bot_user in message.mentions or self._replies_to_bot(message, bot_user):
            return True

        content_lower = message.clean_content.lower()
        return any(re.search(rf"\b{re.escape(name)}\b", content_lower) for name in _wake_names(bot_user, message.guild))

    def _should_respond(self, message: discord.Message, state: GuildChatbotState) -> bool:
        bot_user = self.bot.user
        if not bot_user:
            return False

        # 1. direct mention
        if bot_user in message.mentions:
            return True

        # 2. reply to bot message
        if self._replies_to_bot(message, bot_user):
            return True

        # 3. wake words: the bot's own names always win, configured nicknames keep a roll
        content_lower = message.clean_content.lower()
        if any(re.search(rf"\b{re.escape(name)}\b", content_lower) for name in _wake_names(bot_user, message.guild)):
            return True

        if any(
            re.search(rf"\b{re.escape(nick.lower())}\b", content_lower) for nick in state.trigger_names if nick.strip()
        ):
            return random.random() < 0.80  # noqa: S311

        # 4. active dialogue session
        session = self._active_sessions.get(message.channel.id)
        if session is not None:
            active_user_id, last_time = session
            now = time.monotonic()
            if now - last_time <= self.config.chatbot.session_timeout_seconds:
                if message.author.id == active_user_id:
                    # a reply to a human is part of the same conversation and must not
                    # end the session; only addressing another human does that
                    human_mentions = [m for m in message.mentions if not m.bot and m.id != bot_user.id]
                    if human_mentions:
                        self._active_sessions.pop(message.channel.id, None)
                        return False
                    return True
                # another author speaking no longer ends the session: it falls through to
                # the chime roll, so the bot may still join without stealing the session
            else:
                self._active_sessions.pop(message.channel.id, None)

        # 5. ambient chime in
        now = time.monotonic()
        last_spoke = self._last_unsolicited_reply.get(message.channel.id, 0.0)
        cooldown = self.config.chatbot.chime.cooldown_seconds
        if now - last_spoke < cooldown:
            return False

        return random.random() < self._chime_chance(content_lower, state)  # noqa: S311

    @staticmethod
    def _split_long_text(text: str) -> list[str]:
        """Split one part into Discord-sized chunks, preferring newlines then spaces."""
        chunks: list[str] = []
        remaining = text
        while len(remaining) > 2000:
            split_idx = remaining.rfind("\n", 0, 1990)
            if split_idx == -1:
                split_idx = remaining.rfind(" ", 0, 1990)
            if split_idx == -1:
                split_idx = 1990
            chunks.append(remaining[:split_idx].strip())
            remaining = remaining[split_idx:].strip()
        if remaining:
            chunks.append(remaining)
        return chunks

    @staticmethod
    async def _send_chunk(
        target: discord.Message,
        chunk: str,
        *,
        quote: bool,
        ping: bool,
    ) -> discord.Message:
        """Send one chunk, as a reply to ``target`` when quoting, else to its channel."""
        if quote:
            try:
                return await target.reply(chunk, mention_author=ping)
            except (discord.NotFound, discord.Forbidden):
                logger.debug(
                    "Could not reply to message %s in channel %s; sending to the channel instead",
                    target.id,
                    target.channel.id,
                )
        return await target.channel.send(chunk)

    async def _send_reply(
        self,
        target: discord.Message,
        parts: tuple[str, ...],
        *,
        quote: bool,
        ping: bool,
    ) -> int:
        """Send every part as its own message; only the first carries the quote.

        A part longer than Discord's limit still goes through the chunker, so the cap
        on message count can be exceeded by an unusually long single line.
        """
        first_id = 0
        sent_any = False
        for part in parts:
            for chunk in self._split_long_text(part):
                if sent_any:
                    await asyncio.sleep(_PART_GAP_SECONDS)
                sent = await self._send_chunk(target, chunk, quote=quote and not sent_any, ping=ping)
                if not sent_any:
                    first_id = sent.id
                    sent_any = True
        return first_id

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None:
            return

        allowed_bots = self.config.chatbot.allowed_bot_ids
        is_allowed_bot = message.author.bot and message.author.id in allowed_bots
        if message.author.bot and not is_allowed_bot:
            return

        state = await self._get_or_load_guild_state(message.guild.id)
        if not state.is_enabled or state.channel_id != message.channel.id:
            return

        await self._hydrate_channel(message.channel.id)

        # an allowed bot is an admin decision, so it does not need its own opt-in
        if not is_allowed_bot and not await self._is_user_permitted(message.author.id, state):
            bot_user = self.bot.user
            is_direct = (bot_user in message.mentions) or (
                message.reference is not None
                and isinstance(message.reference.resolved, discord.Message)
                and message.reference.resolved.author.id == (bot_user.id if bot_user else 0)
            )
            if is_direct:
                await message.reply(
                    "Your messages are currently excluded from AI processing due to privacy settings. "
                    "Use `/chatbot privacy opt_in` if you want to chat with me!",
                    mention_author=False,
                )
            return

        cached = self.buffer.add_message(message)
        if cached is None:
            return

        await self._persist_message(cached, message.channel.id, message.guild.id)
        self._schedule_embed_refresh(message)

        if not self._should_respond(message, state):
            return

        self._schedule_reply(message, message.guild.id)

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent) -> None:
        """Attach a link preview Discord added to a message after it was buffered.

        External link previews are generated asynchronously and delivered in a later
        message update, so the line is cached without its image. The raw event is used
        because it fires whether or not the message is in the library's message cache,
        and it carries the updated embeds, so no refetch is needed.
        """
        channel_id = payload.channel_id
        message_id = payload.message_id
        if not self.buffer.holds_message(channel_id, message_id):
            return

        urls = self.buffer.preview_image_urls(payload.message)
        if not urls or not self.buffer.update_attachments(channel_id, message_id, urls):
            return

        logger.debug("Picked up a late link preview for message %s in channel %s", message_id, channel_id)
        await self._update_persisted_attachments(message_id, urls)

    def _schedule_embed_refresh(self, message: discord.Message) -> None:
        """Refetch a URL-only line shortly, as a backstop for a lost update event."""
        if message.attachments or message.embeds:
            return
        content = message.clean_content
        if not isinstance(content, str) or not _URL_RE.search(content):
            return
        if message.id in self._embed_refresh_tasks:
            return
        self._embed_refresh_tasks[message.id] = asyncio.create_task(self._refresh_embed_later(message))

    async def _refresh_embed_later(self, message: discord.Message) -> None:
        """Pick up a link preview that Discord delivered after the message was cached."""
        try:
            await asyncio.sleep(_EMBED_REFRESH_DELAY)
            refreshed = await message.channel.fetch_message(message.id)
            described = self.buffer.describe_message(refreshed)
            if described is None or not described.attachment_urls:
                return
            if self.buffer.update_attachments(message.channel.id, message.id, described.attachment_urls):
                logger.debug(
                    "Picked up a late link preview for message %s in channel %s",
                    message.id,
                    message.channel.id,
                )
                await self._update_persisted_attachments(message.id, described.attachment_urls)
        except (discord.NotFound, discord.Forbidden):
            logger.debug("Could not refetch message %s for a late link preview", message.id)
        except Exception:
            logger.warning("Late link-preview refresh failed for message %s", message.id, exc_info=True)
        finally:
            self._embed_refresh_tasks.pop(message.id, None)

    async def _update_persisted_attachments(self, message_id: int, urls: list[str]) -> None:
        """Store late-discovered image urls so a restart keeps the image."""
        if not self.config.chatbot.history.persist_history:
            return
        async with db.get_session_context() as session:
            repo = ChatbotMessageRepository(session)
            await repo.update_attachments(message_id, urls)

    def _cancel_embed_refreshes(self) -> list[asyncio.Task[None]]:
        tasks = [*self._embed_refresh_tasks.values()]
        self._embed_refresh_tasks.clear()
        for task in tasks:
            if not task.done():
                task.cancel()
        return tasks

    def _schedule_reply(self, message: discord.Message, guild_id: int) -> None:
        """Queue a reply and restart this channel's debounce window."""
        channel_id = message.channel.id
        pacing = self.config.chatbot.pacing
        now = time.monotonic()
        wait_cap = max(
            pacing.reply_debounce_seconds,
            min(
                pacing.reply_debounce_seconds * pacing.typing_wait_multiplier,
                pacing.typing_max_wait_seconds,
            ),
        )
        self._pending_replies[channel_id] = _PendingReply(
            message=message,
            guild_id=guild_id,
            deadline=now + pacing.reply_debounce_seconds,
            expires_at=now + wait_cap,
        )

        worker = self._reply_workers.get(channel_id)
        if worker is None or worker.done():
            self._reply_workers[channel_id] = asyncio.create_task(self._reply_worker(channel_id))

    def _extend_pending_reply(self, pending: _PendingReply) -> None:
        """Push a queued reply's deadline out, never past the burst's hard cap."""
        extend = self.config.chatbot.pacing.typing_extend_seconds
        if extend <= 0:
            return
        extended = min(time.monotonic() + extend, pending.expires_at)
        pending.deadline = max(pending.deadline, extended)

    @commands.Cog.listener()
    async def on_typing(
        self,
        channel: discord.abc.Messageable,
        user: discord.User | discord.Member,
        when: datetime,
    ) -> None:
        """Hold a queued reply while the person it answers is still typing.

        Only the trigger's author extends the window, so another person's typing cannot
        stall someone else's answer. Discord repeats the event roughly every ten seconds
        and never reports when typing stopped, so this can only lengthen the wait, up to
        the configured cap.
        """
        if user.bot or not isinstance(channel, discord.abc.GuildChannel):
            return
        pending = self._pending_replies.get(channel.id)
        if pending is None or pending.message.author.id != user.id:
            return
        self._extend_pending_reply(pending)

    async def _reply_worker(self, channel_id: int) -> None:
        """Wait for quiet, then reply once per burst.

        A message that arrives while the bot is generating is not in that reply; if it
        qualified, this loop picks it up as one follow-up batch instead of skipping it.
        """
        try:
            while (pending := self._pending_replies.get(channel_id)) is not None:
                remaining = pending.deadline - time.monotonic()
                if remaining > 0:
                    await asyncio.sleep(remaining)
                    continue

                self._pending_replies.pop(channel_id, None)
                lock = self._channel_locks.setdefault(channel_id, asyncio.Lock())
                async with lock:
                    try:
                        await self._respond(pending.message, pending.guild_id)
                    except Exception:
                        # keep the worker alive for any follow-up batch instead of
                        # orphaning a queued trigger when one reply fails
                        logger.error("Chatbot reply failed in channel %s", channel_id, exc_info=True)
        finally:
            self._reply_workers.pop(channel_id, None)

    def _cancel_pending_reply(self, channel_id: int) -> None:
        """Drop a queued trigger and stop its worker."""
        self._pending_replies.pop(channel_id, None)
        worker = self._reply_workers.pop(channel_id, None)
        if worker is not None and not worker.done():
            worker.cancel()

    def _cancel_all_pending_replies(self) -> list[asyncio.Task[None]]:
        """Drop every queued trigger; returns the workers so a caller can await them."""
        workers = [*self._reply_workers.values()]
        self._pending_replies.clear()
        self._reply_workers.clear()
        for worker in workers:
            if not worker.done():
                worker.cancel()
        return workers

    async def _reply_target(
        self,
        message: discord.Message,
        *,
        session_owner: int | None,
        addressed: bool,
    ) -> discord.Message:
        """The message the reply should thread under.

        A direct address targets the trigger. An ambient reply during someone else's
        session targets that person's latest message, so the answer anchors to the
        conversation it belongs to instead of the interjector.
        """
        if addressed or session_owner is None or session_owner == message.author.id:
            return message

        target_id = self.buffer.last_message_id_from(message.channel.id, session_owner)
        if target_id is None:
            return message
        try:
            return await message.channel.fetch_message(target_id)
        except (discord.NotFound, discord.Forbidden):
            logger.debug(
                "Could not fetch the session owner's message %s in channel %s; replying to the trigger",
                target_id,
                message.channel.id,
            )
            return message

    async def _respond(self, message: discord.Message, guild_id: int) -> None:
        channel_id = message.channel.id
        bot_user = self.bot.user
        session = self._active_sessions.get(channel_id)
        session_owner = session[0] if session is not None else None

        addressed = self._addresses_bot(message)
        # an active session is being addressed even when someone else's line triggered this
        addressing = addressed or session_owner is not None
        crowded = len(self.buffer.recent_authors(channel_id, self.config.chatbot.pacing.density_window_seconds)) >= 2
        quote = crowded and addressing
        ping = quote and self.config.chatbot.pacing.ping_when_crowded

        referenced = await self._fetch_referenced_image(message)
        chat_history = self.buffer.get_chat_messages(channel_id)
        if referenced is not None:
            chat_history = with_referenced_turn(chat_history, referenced)

        bot_name = bot_user.display_name if bot_user else "Nameless"
        target = await self._reply_target(message, session_owner=session_owner, addressed=addressed)

        # anchor the conversation window on the user's message, not the bot's reply
        owner = message.author.id if addressed or session_owner is None else session_owner
        self._active_sessions[channel_id] = (owner, time.monotonic())

        announced = False

        async def announce(line: str) -> None:
            nonlocal announced
            await message.channel.send(line)
            announced = True

        owner_ids = self.bot.owner_ids or (set() if self.bot.owner_id is None else {self.bot.owner_id})
        context = ToolContext(
            guild=message.guild,
            channel=message.channel if isinstance(message.channel, discord.abc.GuildChannel) else None,
            author=message.author,
            bot_owner_ids=frozenset(owner_ids),
        )

        async with message.channel.typing():
            reply = await self.service.generate_response(
                chat_history,
                bot_name,
                on_interim=announce,
                context=context,
            )
            if reply is None:
                return

            # the service announces as soon as the tool call is seen; this is only for a
            # reply object that arrived with the line already attached
            if reply.interim and not announced and self.config.chatbot.tools.announce_tools:
                await message.channel.send(reply.interim)

            delay = min(max(len(reply.text) * 0.02, 0.6), 2.5)
            await asyncio.sleep(delay)

            if not addressing:
                self._last_unsolicited_reply[channel_id] = time.monotonic()

            parts = reply.parts or (reply.text,)
            reply_id = await self._send_reply(target, parts, quote=quote, ping=ping)
            bot_cached = self.buffer.add_bot_message(
                channel_id,
                bot_name,
                reply.text,
                author_id=bot_user.id if bot_user else 0,
                message_id=reply_id,
            )
            if bot_cached is not None:
                await self._persist_message(bot_cached, channel_id, guild_id)

    async def _fetch_referenced_image(self, message: discord.Message) -> CachedMessage | None:
        """Fetch the replied-to message when its image is not already in context.

        A buffered line is normally left alone, but a line whose link preview never arrived
        has no image yet, so it is refetched and filled in place rather than skipped.
        """
        if not self.config.chatbot.vision.vision:
            return None

        reference = message.reference
        if reference is None:
            return None
        target_id = reference.message_id
        if not isinstance(target_id, int):
            return None

        buffered = self.buffer.holds_message(message.channel.id, target_id)
        if buffered and self.buffer.line_has_images(message.channel.id, target_id):
            return None

        # a resolved reference already arrived with the gateway payload, so no REST call is needed
        target: discord.Message | None = None
        if isinstance(reference.resolved, discord.Message):
            target = reference.resolved
        if target is None:
            try:
                target = await message.channel.fetch_message(target_id)
            except (discord.NotFound, discord.Forbidden):
                logger.debug(
                    "Could not fetch referenced message %s in channel %s; continuing without it",
                    target_id,
                    message.channel.id,
                )
                return None

        cached = self.buffer.describe_message(target)
        if cached is None or not cached.attachment_urls:
            return None

        if buffered:
            # the line is already in history, so fill it in rather than adding it twice
            if self.buffer.update_attachments(message.channel.id, target_id, cached.attachment_urls):
                logger.debug(
                    "Filled in the image for buffered message %s in channel %s",
                    target_id,
                    message.channel.id,
                )
                await self._update_persisted_attachments(target_id, cached.attachment_urls)
            return None

        logger.debug(
            "Re-embedding image from referenced message %s outside channel %s buffer",
            target_id,
            message.channel.id,
        )
        return cached


async def _collect_history(
    channel: discord.TextChannel,
    limit: int,
    *,
    after: int | None = None,
    before: int | None = None,
) -> list[discord.Message]:
    """Newest-first channel messages, so a long outage backfills recent lines, not stale ones.

    With no bounds the newest ``limit`` are requested, for catch-up after downtime. A caller
    that passes ids (the history fetch command) gets that exact range instead, newest-first,
    so a range larger than one page keeps the lines nearest to now and drops the oldest end.
    """
    if after is None and before is None:
        return [message async for message in channel.history(limit=limit)]

    return [
        message
        async for message in channel.history(
            limit=limit,
            after=discord.Object(id=after) if after is not None else None,
            before=discord.Object(id=before) if before is not None else None,
            oldest_first=False,
        )
    ]


def _normalize_chime_word(word: str) -> str:
    """Lowercase and collapse whitespace so stored words match consistently."""
    return " ".join(word.lower().split())


def _parse_chime_words(raw: str) -> dict[str, int]:
    """Parse the stored JSON word map, ignoring malformed entries."""
    try:
        parsed: object = json.loads(raw or "{}")
    except json.JSONDecodeError:
        logger.warning("Ignoring malformed chatbot chime words: %r", raw)
        return {}

    if not isinstance(parsed, dict):
        logger.warning("Ignoring non-object chatbot chime words: %r", raw)
        return {}

    words: dict[str, int] = {}
    for word, points in cast("dict[str, object]", parsed).items():
        if not isinstance(word, str) or not isinstance(points, int) or isinstance(points, bool):
            continue
        if not 1 <= points <= 100:
            continue
        clean_word = _normalize_chime_word(word)
        if len(clean_word) >= 2:
            words[clean_word] = points
    return words


def _wake_names(bot_user: discord.ClientUser | None, guild: discord.Guild | None) -> set[str]:
    """Names that wake the bot: its username, display name, and per-guild nickname."""
    candidates: list[object] = []
    if bot_user is not None:
        candidates.extend((bot_user.name, bot_user.display_name))
    if guild is not None:
        me = getattr(guild, "me", None)
        if me is not None:
            candidates.append(getattr(me, "display_name", None))

    return {name.strip().lower() for name in candidates if isinstance(name, str) and len(name.strip()) >= 2}


_PREVIEW_MAX_CHARS = 3800
_PREVIEW_LEGEND = (
    "[sent an image] is the text a collapsed image leaves behind; [image: ...] is a base64 part that is actually sent."
)


@dataclass(frozen=True, slots=True)
class _PreviewStats:
    embedded: int = 0
    collapsed: int = 0
    text_chars: int = 0
    cached_bytes: int = 0
    uncached: int = 0


def _format_context_preview(
    history: list[ChatTurn],
    size_lookup: Callable[[str], int | None] | None = None,
) -> str:
    """Render the outgoing turns, marking embedded images and collapsed ones."""
    if not history:
        return "The context is empty."

    blocks = [
        f"**{index}. {turn['role']}**\n{_format_turn_content(turn['content'], size_lookup)}"
        for index, turn in enumerate(history, start=1)
    ]
    text = "\n\n".join(blocks)
    if len(text) > _PREVIEW_MAX_CHARS:
        text = f"{text[:_PREVIEW_MAX_CHARS]}\n\n... truncated"
    return text


def _format_turn_content(
    content: str | list[ContentPart],
    size_lookup: Callable[[str], int | None] | None = None,
) -> str:
    if isinstance(content, str):
        return content or "(empty)"

    rendered: list[str] = []
    for part in content:
        if part["type"] == "text":
            rendered.append(part["text"])
            continue
        url = part["image_url"]["url"]
        size = size_lookup(url) if size_lookup is not None else None
        rendered.append(f"[image: {_short_image_ref(url)}, {_image_size_note(size)}]")
    return "\n".join(rendered) or "(empty)"


def _short_image_ref(url: str) -> str:
    cleaned = url.split("?", 1)[0]
    return cleaned.rsplit("/", 1)[-1] or cleaned[:60]


def _image_size_note(size: int | None) -> str:
    if size is None:
        return "not cached"
    return f"~{max(1, round(size / 1024))} KB base64"


def _context_stats(
    history: list[ChatTurn],
    size_lookup: Callable[[str], int | None] | None = None,
) -> _PreviewStats:
    embedded = 0
    collapsed = 0
    text_chars = 0
    cached_bytes = 0
    uncached = 0

    for turn in history:
        content = turn["content"]
        if isinstance(content, str):
            text_chars += len(content)
            collapsed += content.count(IMAGE_PLACEHOLDER)
            continue
        for part in content:
            if part["type"] == "text":
                text_chars += len(part["text"])
                collapsed += part["text"].count(IMAGE_PLACEHOLDER)
                continue
            embedded += 1
            size = size_lookup(part["image_url"]["url"]) if size_lookup is not None else None
            if size is None:
                uncached += 1
            else:
                cached_bytes += size

    return _PreviewStats(
        embedded=embedded,
        collapsed=collapsed,
        text_chars=text_chars,
        cached_bytes=cached_bytes,
        uncached=uncached,
    )


def _payload_note(stats: _PreviewStats) -> str:
    note = f"~{stats.text_chars} chars text"
    if stats.cached_bytes:
        note += f" + ~{max(1, round(stats.cached_bytes / 1024))} KB base64"
    if stats.uncached:
        note += f"; {stats.uncached} image(s) not cached"
    return note
