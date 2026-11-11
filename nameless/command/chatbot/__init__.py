from discord.ext import commands

from nameless.command.chatbot.cog import ChatbotCog
from nameless.config import nameless_config

__all__ = ["ChatbotCog", "setup"]


async def setup(bot: commands.Bot) -> None:
    if nameless_config.chatbot.enabled:
        await bot.add_cog(ChatbotCog(bot))
