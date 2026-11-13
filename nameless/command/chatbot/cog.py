from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from typing import TYPE_CHECKING, override

import discord
from discord import app_commands
from discord.ext import commands

from nameless.command.chatbot.buffer import ChannelChatBuffer
from nameless.command.chatbot.models import CachedMessage, GuildChatbotState
from nameless.command.chatbot.service import ChatbotService
from nameless.db import db
from nameless.db.models import ChatbotMessage
from nameless.db.repositories import (
    ChatbotMessageRepository,
    ChatbotSettingsRepository,
    ChatbotUserPrivacyRepository,
    GuildRepository,
)

if TYPE_CHECKING:
    from nameless.config import NamelessConfig
    from nameless.nameless import Nameless

logger = logging.getLogger(__name__)

__all__ = ["ChatbotCog"]

_NO_PERMISSION_MSG = "Only server managers or bot owner can configure this."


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
            max_messages=chatbot_cfg.history_limit,
            prefixes=bot.config.command.prefixes,
            collect_attachments=chatbot_cfg.vision,
        )
        self.service = ChatbotService(config=chatbot_cfg)
        self._guild_cache: dict[int, GuildChatbotState] = {}
        self._last_unsolicited_reply: dict[int, float] = {}
        self._active_sessions: dict[int, tuple[int, float]] = {}
        self._user_privacy_cache: dict[int, bool | None] = {}
        self._hydrated_channels: set[int] = set()

    @override
    async def cog_unload(self) -> None:
        if hasattr(self, "service") and hasattr(self.service, "client"):
            await self.service.client.close()

    async def _hydrate_channel(self, channel_id: int) -> None:
        """Load persisted history into the buffer once per process per channel."""
        if channel_id in self._hydrated_channels or not self.config.chatbot.persist_history:
            return
        self._hydrated_channels.add(channel_id)

        async with db.get_session_context() as session:
            repo = ChatbotMessageRepository(session)
            rows = await repo.get_recent(channel_id, self.config.chatbot.history_limit)

        if rows:
            self.buffer.hydrate(channel_id, [self._row_to_cached(row) for row in rows])
            logger.debug("Hydrated %d persisted chatbot messages for channel %s", len(rows), channel_id)

    @staticmethod
    def _row_to_cached(row: ChatbotMessage) -> CachedMessage:
        return CachedMessage(
            message_id=row.Id,
            author_id=row.AuthorId,
            author_name=row.AuthorName,
            content=row.Content,
            timestamp=row.Timestamp,
            reply_to_name=row.ReplyToName,
            is_bot=row.IsBot,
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
            Timestamp=cached.timestamp,
        )

    async def _persist_message(self, cached: CachedMessage, channel_id: int, guild_id: int) -> None:
        """Write a buffered line to the database and bound the per-channel store."""
        if not self.config.chatbot.persist_history or cached.message_id == 0:
            return

        async with db.get_session_context() as session:
            repo = ChatbotMessageRepository(session)
            await repo.add(self._cached_to_row(cached, channel_id, guild_id))
            await repo.prune(channel_id, self.config.chatbot.history_store_limit)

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
        for channel_id in list(self._hydrated_channels):
            self.buffer.remove_user(channel_id, user_id)

    async def _clear_channel_history(self, channel_id: int) -> int:
        """Drop a channel's in-memory buffer and stored rows. Returns rows removed."""
        self.buffer.reset(channel_id)
        self._hydrated_channels.discard(channel_id)
        self._active_sessions.pop(channel_id, None)
        self._last_unsolicited_reply.pop(channel_id, None)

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

        memory_lines = self.buffer.reset_all()
        self._hydrated_channels.clear()
        self._active_sessions.clear()
        self._last_unsolicited_reply.clear()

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

    def _should_respond(self, message: discord.Message, state: GuildChatbotState) -> bool:
        bot_user = self.bot.user
        if not bot_user:
            return False

        # 1. direct mention
        if bot_user in message.mentions:
            return True

        # 2. reply to bot message
        if message.reference and message.reference.resolved:
            resolved = message.reference.resolved
            if isinstance(resolved, discord.Message) and resolved.author.id == bot_user.id:
                return True

        # 3. trigger nickname mention (whole-word match)
        content_lower = message.clean_content.lower()
        if any(
            re.search(rf"\b{re.escape(nick.lower())}\b", content_lower)
            for nick in state.trigger_names
            if nick.strip()
        ):
            return random.random() < 0.80  # noqa: S311

        # 4. active dialogue session
        session = self._active_sessions.get(message.channel.id)
        if session is not None:
            active_user_id, last_time = session
            now = time.monotonic()
            if now - last_time <= self.config.chatbot.session_timeout_seconds:
                if message.author.id == active_user_id:
                    if message.reference and message.reference.resolved:
                        resolved = message.reference.resolved
                        if isinstance(resolved, discord.Message) and resolved.author.id != bot_user.id:
                            self._active_sessions.pop(message.channel.id, None)
                            return False
                    human_mentions = [m for m in message.mentions if not m.bot and m.id != bot_user.id]
                    if human_mentions:
                        self._active_sessions.pop(message.channel.id, None)
                        return False
                    return True
                else:
                    self._active_sessions.pop(message.channel.id, None)
            else:
                self._active_sessions.pop(message.channel.id, None)

        # 5. ambient chime in
        now = time.monotonic()
        last_spoke = self._last_unsolicited_reply.get(message.channel.id, 0.0)
        cooldown = self.config.chatbot.cooldown_seconds
        if now - last_spoke < cooldown:
            return False

        return random.random() < self.config.chatbot.chime_in_chance  # noqa: S311

    async def _send_chunked_reply(self, message: discord.Message, reply_text: str, is_direct: bool) -> int:
        chunks: list[str] = []
        remaining = reply_text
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

        first_id = 0
        for i, chunk in enumerate(chunks):
            if i == 0 and (is_direct or (random.random() < 0.6)):  # noqa: S311
                sent = await message.reply(chunk, mention_author=False)
            else:
                sent = await message.channel.send(chunk)
            if i == 0:
                first_id = sent.id
        return first_id

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or message.guild is None:
            return

        state = await self._get_or_load_guild_state(message.guild.id)
        if not state.is_enabled or state.channel_id != message.channel.id:
            return

        await self._hydrate_channel(message.channel.id)

        if not await self._is_user_permitted(message.author.id, state):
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

        if not self._should_respond(message, state):
            return

        session = self._active_sessions.get(message.channel.id)
        is_active_session = session is not None and session[0] == message.author.id

        bot_user = self.bot.user
        is_direct = (
            (bot_user in message.mentions)
            or (
                message.reference is not None
                and isinstance(message.reference.resolved, discord.Message)
                and message.reference.resolved.author.id == (bot_user.id if bot_user else 0)
            )
            or is_active_session
        )

        chat_history = self.buffer.get_chat_messages(message.channel.id)
        bot_name = bot_user.display_name if bot_user else "Nameless"

        async with message.channel.typing():
            reply_text = await self.service.generate_response(chat_history, bot_name)
            if not reply_text:
                self._active_sessions.pop(message.channel.id, None)
                return

            delay = min(max(len(reply_text) * 0.02, 0.6), 2.5)
            await asyncio.sleep(delay)

            self._active_sessions[message.channel.id] = (message.author.id, time.monotonic())

            if not is_direct:
                self._last_unsolicited_reply[message.channel.id] = time.monotonic()

            reply_id = await self._send_chunked_reply(message, reply_text, is_direct)
            bot_cached = self.buffer.add_bot_message(
                message.channel.id,
                bot_name,
                reply_text,
                author_id=bot_user.id if bot_user else 0,
                message_id=reply_id,
            )
            if bot_cached is not None:
                await self._persist_message(bot_cached, message.channel.id, message.guild.id)
