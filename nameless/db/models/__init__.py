"""Every SQLModel table, imported so they register on the shared metadata.

Alembic autogenerate and any code that inspects ``metadata.tables`` depend on
these modules having been imported, so this package is the single import point.
"""

from __future__ import annotations

from nameless.db.models.chatbot import ChatbotSettings
from nameless.db.models.crossover import CrossChatConnection, CrossChatMessage, CrossChatRoom
from nameless.db.models.guild import Guild
from nameless.db.models.music import PlayerSettings
from nameless.db.models.user import User

__all__ = [
    "ChatbotSettings",
    "CrossChatConnection",
    "CrossChatMessage",
    "CrossChatRoom",
    "Guild",
    "PlayerSettings",
    "User",
]
