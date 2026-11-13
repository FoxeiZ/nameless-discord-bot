from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest
from nameless.command.chatbot.cog import ChatbotCog
from nameless.command.chatbot.models import GuildChatbotState
from nameless.config import NamelessConfig


@pytest.fixture(autouse=True)
def _disable_persistence(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep these tests as pure response-logic units with no database.

    ``on_message`` now hydrates and persists through the shared engine; these tests
    construct a cog with a mock bot and no ``db.init``, so both are stubbed out.
    Persistence itself is covered by tests/test_chatbot_repo.py.
    """

    async def _noop(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(ChatbotCog, "_hydrate_channel", _noop)
    monkeypatch.setattr(ChatbotCog, "_persist_message", _noop)


@pytest.mark.asyncio
async def test_chatbot_cog_ignores_bots():
    bot = MagicMock()
    bot.config = NamelessConfig()
    cog = ChatbotCog(bot)
    cog._user_privacy_cache[2000] = True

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
    cog._user_privacy_cache[2000] = True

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
    cog._user_privacy_cache[2000] = True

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


@pytest.mark.asyncio
async def test_chatbot_cog_active_session_followup_responds():
    bot = MagicMock()
    bot.config = NamelessConfig()
    bot_user = MagicMock(spec=discord.ClientUser)
    bot_user.id = 1000
    bot_user.display_name = "Nameless"
    bot.user = bot_user

    cog = ChatbotCog(bot)
    cog._active_sessions[555] = (2000, 100000.0)
    cog._user_privacy_cache[2000] = True

    # follow-up message without mention or trigger name
    message = MagicMock(spec=discord.Message)
    message.author.bot = False
    message.author.id = 2000
    message.guild = MagicMock()
    message.guild.id = 123
    message.channel.id = 555
    message.clean_content = "what's on your mind?"
    message.mentions = []
    message.reference = None
    message.reply = AsyncMock()
    message.channel.send = AsyncMock()

    typing_ctx = MagicMock()
    typing_ctx.__aenter__ = AsyncMock(return_value=None)
    typing_ctx.__aexit__ = AsyncMock(return_value=None)
    message.channel.typing.return_value = typing_ctx

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    with (
        patch("time.monotonic", return_value=100010.0),
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.service, "generate_response", new_callable=AsyncMock, return_value="just chilling"),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        message.reply.assert_awaited_once_with("just chilling", mention_author=False)
        assert 555 in cog._active_sessions
        assert cog._active_sessions[555][0] == 2000


@pytest.mark.asyncio
async def test_chatbot_cog_active_session_interrupted_by_another_user():
    bot = MagicMock()
    bot.config = NamelessConfig()
    bot_user = MagicMock(spec=discord.ClientUser)
    bot_user.id = 1000
    bot.user = bot_user

    cog = ChatbotCog(bot)
    cog._active_sessions[555] = (2000, 100000.0)
    cog._user_privacy_cache[2000] = True

    message = MagicMock(spec=discord.Message)
    message.author.bot = False
    message.author.id = 3000  # different user
    message.channel.id = 555
    message.clean_content = "hello everyone"
    message.mentions = []
    message.reference = None

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    with (
        patch("time.monotonic", return_value=100010.0),
        # force the ambient chime-in roll to fail so the assertion is deterministic;
        # otherwise this test flakes on the default 5% chime_in_chance
        patch("nameless.command.chatbot.cog.random.random", return_value=1.0),
    ):
        # different user speaks, so active session should be cleared and message ignored (ambient 0%)
        assert cog._should_respond(message, state) is False
        assert 555 not in cog._active_sessions


@pytest.mark.asyncio
async def test_chatbot_cog_active_session_survives_reply_to_human():
    """Replying to another human mid-session must not end the conversation.

    Regression: the session rule used to clear itself whenever a message was a reply
    to anyone other than the bot, so a mid-conversation reply to a friend fell silent.
    """
    bot = MagicMock()
    bot.config = NamelessConfig()
    bot_user = MagicMock(spec=discord.ClientUser)
    bot_user.id = 1000
    bot.user = bot_user

    cog = ChatbotCog(bot)
    cog._active_sessions[555] = (2000, 100000.0)

    human = MagicMock(spec=discord.Member)
    human.id = 3000
    human.bot = False

    message = MagicMock(spec=discord.Message)
    message.author.bot = False
    message.author.id = 2000
    message.channel.id = 555
    message.clean_content = "here's the gif"
    message.mentions = []
    ref = MagicMock()
    resolved = MagicMock(spec=discord.Message)
    resolved.author.id = 3000  # replying to a human, not the bot
    ref.resolved = resolved
    message.reference = ref

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    with patch("time.monotonic", return_value=100010.0):
        assert cog._should_respond(message, state) is True
        assert 555 in cog._active_sessions


@pytest.mark.asyncio
async def test_chatbot_cog_active_session_cleared_when_addressing_another_human():
    bot = MagicMock()
    bot.config = NamelessConfig()
    bot_user = MagicMock(spec=discord.ClientUser)
    bot_user.id = 1000
    bot.user = bot_user

    cog = ChatbotCog(bot)
    cog._active_sessions[555] = (2000, 100000.0)

    human = MagicMock(spec=discord.Member)
    human.id = 3000
    human.bot = False

    message = MagicMock(spec=discord.Message)
    message.author.bot = False
    message.author.id = 2000
    message.channel.id = 555
    message.clean_content = "hey <@3000> look"
    message.mentions = [human]
    message.reference = None

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    with (
        patch("time.monotonic", return_value=100010.0),
        patch("nameless.command.chatbot.cog.random.random", return_value=1.0),
    ):
        assert cog._should_respond(message, state) is False
        assert 555 not in cog._active_sessions


@pytest.mark.asyncio
async def test_chatbot_cog_active_session_cleared_on_silence():
    bot = MagicMock()
    bot.config = NamelessConfig()
    bot_user = MagicMock(spec=discord.ClientUser)
    bot_user.id = 1000
    bot_user.display_name = "Nameless"
    bot.user = bot_user

    cog = ChatbotCog(bot)
    cog._active_sessions[555] = (2000, 100000.0)
    cog._user_privacy_cache[2000] = True

    message = MagicMock(spec=discord.Message)
    message.author.bot = False
    message.author.id = 2000
    message.guild = MagicMock()
    message.guild.id = 123
    message.channel.id = 555
    message.clean_content = "bye!"
    message.mentions = []
    message.reference = None

    typing_ctx = MagicMock()
    typing_ctx.__aenter__ = AsyncMock(return_value=None)
    typing_ctx.__aexit__ = AsyncMock(return_value=None)
    message.channel.typing.return_value = typing_ctx

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    with (
        patch("time.monotonic", return_value=100010.0),
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.service, "generate_response", new_callable=AsyncMock, return_value=None),
    ):
        await cog.on_message(message)
        assert 555 not in cog._active_sessions


@pytest.mark.asyncio
async def test_chatbot_cog_privacy_opt_out_drops_ambient_messages():
    bot = MagicMock()
    bot.config = NamelessConfig()
    cog = ChatbotCog(bot)
    cog._user_privacy_cache[2000] = False

    message = MagicMock(spec=discord.Message)
    message.author.bot = False
    message.author.id = 2000
    message.guild = MagicMock()
    message.guild.id = 123
    message.channel.id = 555
    message.clean_content = "some ambient chat"
    message.mentions = []
    message.reference = None

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True, require_opt_in=False)

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.buffer, "add_message") as mock_add,
    ):
        await cog.on_message(message)
        mock_add.assert_not_called()


@pytest.mark.asyncio
async def test_chatbot_cog_privacy_opt_out_direct_mention_replies_with_notice():
    bot = MagicMock()
    bot.config = NamelessConfig()
    bot_user = MagicMock(spec=discord.ClientUser)
    bot_user.id = 1000
    bot.user = bot_user

    cog = ChatbotCog(bot)
    cog._user_privacy_cache[2000] = False

    message = MagicMock(spec=discord.Message)
    message.author.bot = False
    message.author.id = 2000
    message.guild = MagicMock()
    message.guild.id = 123
    message.channel.id = 555
    message.clean_content = "<@1000> hello"
    message.mentions = [bot_user]
    message.reference = None
    message.reply = AsyncMock()

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True, require_opt_in=False)

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.buffer, "add_message") as mock_add,
    ):
        await cog.on_message(message)
        mock_add.assert_not_called()
        message.reply.assert_awaited_once()
        assert "excluded from AI processing" in message.reply.call_args[0][0]


@pytest.mark.asyncio
async def test_chatbot_cog_privacy_strict_mode_blocks_unregistered_users():
    bot = MagicMock()
    bot.config = NamelessConfig()
    cog = ChatbotCog(bot)
    cog._user_privacy_cache[2000] = None

    message = MagicMock(spec=discord.Message)
    message.author.bot = False
    message.author.id = 2000
    message.guild = MagicMock()
    message.guild.id = 123
    message.channel.id = 555
    message.clean_content = "hello"
    message.mentions = []
    message.reference = None

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True, require_opt_in=True)

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.buffer, "add_message") as mock_add,
    ):
        await cog.on_message(message)
        mock_add.assert_not_called()


@pytest.mark.asyncio
async def test_chatbot_cog_privacy_strict_mode_allows_opted_in_users():
    bot = MagicMock()
    bot.config = NamelessConfig()
    bot_user = MagicMock(spec=discord.ClientUser)
    bot_user.id = 1000
    bot.user = bot_user

    cog = ChatbotCog(bot)
    cog._user_privacy_cache[2000] = True

    message = MagicMock(spec=discord.Message)
    message.author.bot = False
    message.author.id = 2000
    message.guild = MagicMock()
    message.guild.id = 123
    message.channel.id = 555
    message.clean_content = "<@1000> hello"
    message.mentions = [bot_user]
    message.reference = None
    message.reply = AsyncMock()

    typing_ctx = MagicMock()
    typing_ctx.__aenter__ = AsyncMock(return_value=None)
    typing_ctx.__aexit__ = AsyncMock(return_value=None)
    message.channel.typing.return_value = typing_ctx

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True, require_opt_in=True)

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.service, "generate_response", new_callable=AsyncMock, return_value="hello!"),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        message.reply.assert_awaited_once_with("hello!", mention_author=False)
