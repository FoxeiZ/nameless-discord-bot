"""Shared typing base for music cog mixins."""

from __future__ import annotations

from typing import TYPE_CHECKING

from discord.ext import commands

if TYPE_CHECKING:
    import pomice

    from nameless.command.music.cache import TrackCache
    from nameless.command.music.player_manager import PlayerManager
    from nameless.command.music.ui.track_selector import TrackSelector
    from nameless.nameless import Nameless

__all__ = ["MusicCogBase"]


class MusicCogBase(commands.Cog):
    """Base Cog subclass declaring shared runtime attributes for Pyright strict checking."""

    if TYPE_CHECKING:
        bot: Nameless
        cache: TrackCache
        node_pool: pomice.NodePool
        player_manager: PlayerManager
        track_selector: TrackSelector

        def __init__(
            self,
            bot: Nameless,
            cache: TrackCache,
            node_pool: pomice.NodePool,
            player_manager: PlayerManager,
            track_selector: TrackSelector,
        ) -> None:
            self.bot = bot
            self.cache = cache
            self.node_pool = node_pool
            self.player_manager = player_manager
            self.track_selector = track_selector
