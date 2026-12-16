"""Repository implementations, one module per model family."""

from __future__ import annotations

from nameless.db.repositories.base import BaseRepository
from nameless.db.repositories.chatbot import (
    ChatbotMessageRepository,
    ChatbotSettingsRepository,
    ChatbotUserPrivacyRepository,
)
from nameless.db.repositories.guild import GuildRepository, UserRepository
from nameless.db.repositories.music import (
    ArtistPlayStat,
    GuildAutoplayContext,
    MusicListeningStats,
    MusicStatsRepository,
    PlayerSettingsRepository,
    PlayerSnapshotRepository,
    TrackPlayStat,
)
from nameless.db.repositories.webradio import WebRadioRepository

__all__ = [
    "ArtistPlayStat",
    "BaseRepository",
    "ChatbotMessageRepository",
    "ChatbotSettingsRepository",
    "ChatbotUserPrivacyRepository",
    "GuildAutoplayContext",
    "GuildRepository",
    "MusicListeningStats",
    "MusicStatsRepository",
    "PlayerSettingsRepository",
    "PlayerSnapshotRepository",
    "TrackPlayStat",
    "UserRepository",
    "WebRadioRepository",
]
