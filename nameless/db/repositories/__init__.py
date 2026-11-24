"""Repository implementations, one module per model family."""

from __future__ import annotations

from nameless.db.repositories.base import BaseRepository
from nameless.db.repositories.chatbot import (
    ChatbotMessageRepository,
    ChatbotSettingsRepository,
    ChatbotUserPrivacyRepository,
)
from nameless.db.repositories.guild import GuildRepository, UserRepository
from nameless.db.repositories.music import PlayerSettingsRepository

__all__ = [
    "BaseRepository",
    "ChatbotMessageRepository",
    "ChatbotSettingsRepository",
    "ChatbotUserPrivacyRepository",
    "GuildRepository",
    "PlayerSettingsRepository",
    "UserRepository",
]
