from __future__ import annotations

from typing import TYPE_CHECKING

from nameless.command.chatbot.cog import ChatbotCog

if TYPE_CHECKING:
    from discord.ext import commands

    from nameless.nameless import Nameless

__all__ = ["ChatbotCog", "setup", "teardown"]


REQUIRES_FULL_RESTART = True
COG_CONFIG_KEY = "chatbot"


async def setup(bot: Nameless) -> None:
    await bot.add_cog(ChatbotCog(bot))


async def teardown(bot: commands.Bot) -> None:
    await bot.remove_cog(ChatbotCog.__cog_name__)
