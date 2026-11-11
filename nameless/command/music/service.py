"""Lavalink process lifecycle management service."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from nameless.command.music.player import lavalink

if TYPE_CHECKING:
    from nameless.config import LavalinkHostSettings
    from nameless.nameless import Nameless

logger = logging.getLogger(__name__)

__all__ = ["LavalinkService"]


class LavalinkService:
    """Manages the background lifecycle of an embedded Lavalink instance."""

    def __init__(
        self,
        bot: Nameless,
        settings: LavalinkHostSettings | None = None,
    ) -> None:
        self.bot = bot
        self.settings = settings or bot.config.lavalink_host_settings
        self._start_task: asyncio.Task[None] | None = None
        self._is_running = False

    @property
    def is_running(self) -> bool:
        """Check whether the service is actively running."""
        return self._is_running

    def start_background(self) -> asyncio.Task[None] | None:
        """Launch Lavalink in the background without blocking caller."""
        if not self.settings.auto_start:
            logger.debug("Lavalink auto-start is disabled in configuration.")
            return None

        if self._start_task is not None and not self._start_task.done():
            logger.warning("Lavalink background service is already starting or running.")
            return self._start_task

        self._start_task = self.bot.loop.create_task(self._run_lavalink())
        return self._start_task

    async def _run_lavalink(self) -> None:
        """Execute Lavalink download, check, and process initiation."""
        logger.info("Starting Lavalink server in background...")
        try:
            await lavalink.main(self.bot.loop, self.settings.auto_update)
            self._is_running = True
            logger.info("Lavalink server process initiated.")
        except asyncio.CancelledError:
            logger.info("Lavalink start task cancelled.")
            raise
        except ImportError:
            logger.warning("Could not import lavalink module. Lavalink auto-start disabled.")
        except Exception:
            logger.exception("Failed to start Lavalink server")

    async def stop(self) -> None:
        """Stop the Lavalink server and cancel background start tasks."""
        if self._start_task is not None and not self._start_task.done():
            self._start_task.cancel()
            self._start_task = None

        if self.settings.auto_start or self._is_running:
            logger.info("Stopping Lavalink server process...")
            try:
                await lavalink.stop()
                self._is_running = False
                logger.info("Lavalink server stopped.")
            except Exception:
                logger.exception("Error while stopping Lavalink server")
