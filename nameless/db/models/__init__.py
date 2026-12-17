"""Every SQLModel table, imported so they register on the shared metadata.

Alembic autogenerate and any code that inspects ``metadata.tables`` depend on
these modules having been imported, so this package is the single import point.
"""

from __future__ import annotations

from nameless.db.models.chatbot import ChatbotMessage, ChatbotSettings, ChatbotUserPrivacy
from nameless.db.models.guild import Guild
from nameless.db.models.music import MusicPlayEvent, PersistedPlayerSnapshot, PlayerSettings
from nameless.db.models.user import User
from nameless.db.models.webradio import WebRadioSettings

__all__ = [
    "ChatbotMessage",
    "ChatbotSettings",
    "ChatbotUserPrivacy",
    "Guild",
    "MusicPlayEvent",
    "PersistedPlayerSnapshot",
    "PlayerSettings",
    "User",
    "WebRadioSettings",
]
