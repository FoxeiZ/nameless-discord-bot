"""Repository implementations, one module per model family."""

from __future__ import annotations

from nameless.db.repositories.base import BaseRepository
from nameless.db.repositories.chatbot import ChatbotSettingsRepository
from nameless.db.repositories.crossover import (
    CrossChatConnectionRepository,
    CrossChatMessageRepository,
    CrossChatRoomRepository,
)
from nameless.db.repositories.guild import GuildRepository, UserRepository

__all__ = [
    "BaseRepository",
    "ChatbotSettingsRepository",
    "CrossChatConnectionRepository",
    "CrossChatMessageRepository",
    "CrossChatRoomRepository",
    "GuildRepository",
    "UserRepository",
]
