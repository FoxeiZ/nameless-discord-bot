from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest
from nameless.command.chatbot.cog import ChatbotCog
from nameless.command.chatbot.models import GuildChatbotState
from nameless.config import NamelessConfig


@pytest.mark.asyncio
async def test_chatbot_cog_ignores_bots():
    bot = MagicMock()
    bot.config = NamelessConfig()
    cog = ChatbotCog(bot)

    message = MagicMock(spec=discord.Message)
    message.author.bot = True
    message.guild = MagicMock()

    with patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock) as mock_state:
        await cog.on_message(message)
        mock_state.assert_not_called()


@pytest.mark.asyncio
async def test_chatbot_cog_ignores_wrong_channel():
    bot = MagicMock()
    bot.config = NamelessConfig()
    cog = ChatbotCog(bot)

    message = MagicMock(spec=discord.Message)
    message.author.bot = False
    message.guild = MagicMock()
    message.guild.id = 123
    message.channel.id = 999  # not active channel

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)
    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.service, "generate_response", new_callable=AsyncMock) as mock_gen,
    ):
        await cog.on_message(message)
        mock_gen.assert_not_called()


@pytest.mark.asyncio
async def test_chatbot_cog_direct_mention_responds():
    bot = MagicMock()
    bot.config = NamelessConfig()
    bot_user = MagicMock(spec=discord.ClientUser)
    bot_user.id = 1000
    bot_user.display_name = "Nameless"
    bot.user = bot_user

    cog = ChatbotCog(bot)

    message = MagicMock(spec=discord.Message)
    message.author.bot = False
    message.author.id = 2000
    message.guild = MagicMock()
    message.guild.id = 123
    message.channel.id = 555
    message.clean_content = "<@1000> hey friend"
    message.mentions = [bot_user]
    message.reference = None
    message.reply = AsyncMock()
    message.channel.send = AsyncMock()

    typing_ctx = MagicMock()
    typing_ctx.__aenter__ = AsyncMock(return_value=None)
    typing_ctx.__aexit__ = AsyncMock(return_value=None)
    message.channel.typing.return_value = typing_ctx

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.service, "generate_response", new_callable=AsyncMock, return_value="hey! how is it going?"),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        message.reply.assert_awaited_once_with("hey! how is it going?", mention_author=False)
