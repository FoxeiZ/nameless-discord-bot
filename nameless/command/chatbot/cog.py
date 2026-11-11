from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import TYPE_CHECKING, override

import discord
from discord import app_commands
from discord.ext import commands

from nameless.command.chatbot.buffer import ChannelChatBuffer
from nameless.command.chatbot.models import GuildChatbotState
from nameless.command.chatbot.service import ChatbotService
from nameless.config import NamelessConfig
from nameless.db import db
from nameless.db.repositories import ChatbotSettingsRepository, GuildRepository

if TYPE_CHECKING:
    from nameless.nameless import Nameless

logger = logging.getLogger(__name__)

__all__ = ["ChatbotCog"]

_NO_PERMISSION_MSG = "Only server managers or bot owner can configure this."


class ChatbotCog(commands.Cog):
    chatbot_group = app_commands.Group(
        name="chatbot",
        description="Chatbot management and configuration",
        default_permissions=discord.Permissions(manage_guild=True),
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

    def __init__(self, bot: Nameless) -> None:
        self.bot: Nameless = bot
        cfg = getattr(bot, "config", None)
        self.config: NamelessConfig = cfg if isinstance(cfg, NamelessConfig) else NamelessConfig()
        self.buffer = ChannelChatBuffer(
            max_messages=self.config.chatbot.history_limit,
            prefixes=self.config.command.prefixes,
        )
        self.service = ChatbotService(config=self.config.chatbot)
        self._guild_cache: dict[int, GuildChatbotState] = {}
        self._last_unsolicited_reply: dict[int, float] = {}

    @override
    async def cog_unload(self) -> None:
        if hasattr(self, "service") and hasattr(self.service, "client"):
            await self.service.client.close()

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
                )
            else:
                names = [name.strip() for name in settings.TriggerNames.split(",") if name.strip()]
                state = GuildChatbotState(
                    guild_id=guild_id,
                    channel_id=settings.ChannelId,
                    trigger_names=names or list(self.config.chatbot.default_trigger_names),
                    is_enabled=settings.IsEnabled and settings.ChannelId > 0,
                )

        self._guild_cache[guild_id] = state
        return state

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
        embed.add_field(name="Trigger Nicknames", value=nicknames_text, inline=False)

        await interaction.response.send_message(embed=embed, ephemeral=True)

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

        # 3. trigger nickname mention
        content_lower = message.clean_content.lower()
        if any(nick.lower() in content_lower for nick in state.trigger_names):
            return random.random() < 0.80  # noqa: S311

        # 4. ambient chime in
        now = time.monotonic()
        last_spoke = self._last_unsolicited_reply.get(message.channel.id, 0.0)
        cooldown = self.config.chatbot.cooldown_seconds
        if now - last_spoke < cooldown:
            return False

        return random.random() < self.config.chatbot.chime_in_chance  # noqa: S311

    async def _send_chunked_reply(self, message: discord.Message, reply_text: str, is_direct: bool) -> None:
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

        for i, chunk in enumerate(chunks):
            if i == 0 and (is_direct or (random.random() < 0.6)):  # noqa: S311
                await message.reply(chunk, mention_author=False)
            else:
                await message.channel.send(chunk)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or message.guild is None:
            return

        state = await self._get_or_load_guild_state(message.guild.id)
        if not state.is_enabled or state.channel_id != message.channel.id:
            return

        cached = self.buffer.add_message(message)
        if cached is None:
            return

        if not self._should_respond(message, state):
            return

        bot_user = self.bot.user
        is_direct = (bot_user in message.mentions) or (
            message.reference is not None
            and isinstance(message.reference.resolved, discord.Message)
            and message.reference.resolved.author.id == (bot_user.id if bot_user else 0)
        )

        chat_history = self.buffer.get_formatted_history(message.channel.id)
        bot_name = bot_user.display_name if bot_user else "Nameless"

        async with message.channel.typing():
            reply_text = await self.service.generate_response(chat_history, bot_name)
            if not reply_text:
                return

            delay = min(max(len(reply_text) * 0.03, 1.0), 5.0)
            await asyncio.sleep(delay)

            if not is_direct:
                self._last_unsolicited_reply[message.channel.id] = time.monotonic()

            await self._send_chunked_reply(message, reply_text, is_direct)
