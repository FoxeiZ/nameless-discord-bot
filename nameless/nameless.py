from __future__ import annotations

import importlib
import inspect
import logging
import os
import pkgutil
import signal
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, override

import discord
from discord import ActivityType, Permissions, app_commands
from discord.ext import commands

import nameless.command
from nameless.command.music.exceptions import MusicError
from nameless.command.music.service import LavalinkService
from nameless.config import NamelessConfig, nameless_config
from nameless.db import db
from nameless.db.migrations import upgrade_to_head

if TYPE_CHECKING:
    from types import FrameType

__all__ = ["Nameless"]


def _forward_sigbreak_to_sigint(_signum: int, _frame: FrameType | None) -> None:
    """Convert Windows CTRL_BREAK_EVENT into SIGINT so asyncio runs graceful shutdown."""
    signal.raise_signal(signal.SIGINT)


def _unwrap_error(error: Exception) -> Exception:
    """Unwrap nested command invocation error wrappers to their root exception."""
    current: Exception = error
    seen: set[int] = {id(current)}
    while True:
        nested = getattr(current, "original", None)
        if not isinstance(nested, Exception) or id(nested) in seen:
            return current
        seen.add(id(nested))
        current = nested


class Nameless(commands.Bot):
    """Customized Discord instance, or so called, nameless* bot."""

    def __init__(self, *args: object, config: NamelessConfig | None = None, **kwargs: object) -> None:
        self.config: NamelessConfig = config or nameless_config
        self.is_shutting_down: bool = False
        self.start_time: datetime | None = None

        _intents: discord.Intents = discord.Intents.default()
        _intents.message_content = True
        _intents.members = True

        _prefixes: set[str] = set(self.config.command.prefixes)
        _prefixes.add("nl.")

        super().__init__(
            _prefixes,
            *args,
            intents=_intents,
            description=self.config.nameless.description,
            **kwargs,
        )

        # registered here rather than in setup_hook so the window where the tree
        # falls back to the library default handler does not exist
        self.tree.on_error = self.on_app_command_error

    @override
    async def setup_hook(self) -> None:
        db_url: str | None = self.config.database.url
        await db.init(database_url=db_url, echo=self.config.database.echo)
        await upgrade_to_head(db_url)
        await self._register_commands()

        logging.info("Syncing commands.")
        if self.config.dev.enabled:
            if self.config.dev.server_sync_ids:
                for guild_id in self.config.dev.server_sync_ids:
                    guild = discord.Object(id=guild_id)
                    self.tree.copy_global_to(guild=guild)
                    await self.tree.sync(guild=guild)
                    logging.info(f"Synced commands to guild ID: {guild_id}")
            else:
                await self.tree.sync()
                logging.info("Synced commands globally in development mode.")
        else:
            logging.info("Skipping automatic global command tree sync on startup in production mode.")
            logging.info("Use the owner sync command to sync application commands.")

        logging.warning("Text-based Commands should be available now.")

    async def on_ready(self) -> None:
        logging.info("Setting presence.")
        await self._change_presence()

        assert self.user is not None
        logging.info("Logged in as %s (ID: %s)", str(self.user), self.user.id)

        logging.info("nameless* is now operational!")
        self.start_time = datetime.now(UTC)

    @override
    async def on_command_error(
        self,
        context: commands.Context[Any],
        exception: commands.CommandError,
    ) -> None:
        """Global error handler for prefix and hybrid commands."""
        # prevent double handling if command has a local error handler
        if hasattr(context.command, "on_error"):
            return

        # prevent double handling if cog has a cog_command_error listener
        if context.cog and context.cog.has_error_handler():
            return

        # unwrap nested CommandInvokeError / HybridCommandError wrappers
        original_error: Exception = _unwrap_error(exception)

        # delegate or suppress music errors handled at the player level
        if isinstance(original_error, MusicError) or isinstance(exception, MusicError):
            return

        if isinstance(exception, commands.CommandNotFound):
            logging.debug("Command not found: %s", context.message.content)
            return

        if isinstance(exception, commands.NotOwner):
            logging.warning("User %s attempted to use owner command: %s", context.author, context.command)
            await context.send("You do not have permission to use this command.")
            return

        if isinstance(exception, commands.MissingPermissions):
            missing_perms = ", ".join(exception.missing_permissions)
            logging.warning("User %s missing permissions (%s) for %s", context.author, missing_perms, context.command)
            await context.send(f"You are missing permissions to execute this command: {missing_perms}")
            return

        if isinstance(exception, commands.BotMissingPermissions):
            missing_perms = ", ".join(exception.missing_permissions)
            logging.warning("Bot missing permissions (%s) for %s", missing_perms, context.command)
            await context.send(f"I am missing permissions to execute this command: {missing_perms}")
            return

        if isinstance(exception, commands.UserInputError):
            logging.debug("User input error in %s: %s", context.command, exception)
            await context.send(f"Invalid command usage: {exception}")
            return

        logging.error("Unhandled error in command %s: %s", context.command, exception, exc_info=exception)
        embed = discord.Embed(
            title="Command Error",
            description="Something went wrong during command execution. Please report this issue if it persists.",
            color=discord.Color.red(),
        )
        try:
            await context.send(embed=embed)
        except Exception:
            logging.exception("Failed to send command error notification to channel")

    async def on_app_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        """Global error handler for application (slash) commands."""
        original_error: Exception = _unwrap_error(error)

        if isinstance(original_error, MusicError) or isinstance(error, MusicError):
            return

        if isinstance(error, app_commands.CommandNotFound):
            logging.debug("Application command not found for interaction %s", interaction.id)
            return

        if isinstance(error, app_commands.CheckFailure):
            logging.warning("Check failed for application command used by %s: %s", interaction.user, error)
            message = "You do not have permission to run this application command."
        else:
            logging.error(
                "Unhandled error in application command for user %s: %s",
                interaction.user,
                error,
                exc_info=error,
            )
            message = (
                "Something went wrong during application command execution. Please report this issue if it persists."
            )

        embed = discord.Embed(
            title="Application Command Error",
            description=message,
            color=discord.Color.red(),
        )

        try:
            if interaction.response.is_done():
                await interaction.followup.send(embed=embed, ephemeral=True)
            else:
                await interaction.response.send_message(embed=embed, ephemeral=True)
        except Exception:
            logging.exception("Failed to send application command error response for interaction %s", interaction.id)

    def start_bot(self, *, is_debug: bool = False) -> None:
        """Start the bot."""
        logging.info(f"This bot will now start in {'debug' if is_debug else 'production'} mode.")
        sigbreak = getattr(signal, "SIGBREAK", None)
        if isinstance(sigbreak, int):
            signal.signal(sigbreak, _forward_sigbreak_to_sigint)
        self.run(os.getenv("TOKEN", ""), log_handler=None)

    @override
    async def close(self) -> None:
        logging.warning("Shutting down...")
        self.is_shutting_down = True

        cog = self.get_cog("music")
        prepare_shutdown = getattr(cog, "prepare_for_shutdown", None)
        if callable(prepare_shutdown):
            try:
                result = prepare_shutdown()
                if inspect.isawaitable(result):
                    await result
            except Exception:
                logging.exception("Error while saving active music sessions during shutdown")

        disconnect_nodes = getattr(cog, "disconnect_nodes", None)
        if callable(disconnect_nodes):
            # disconnect Pomice nodes before terminating Lavalink so ResumableNode does not start a reconnect loop
            try:
                result = disconnect_nodes()
                if inspect.isawaitable(result):
                    await result
            except Exception:
                logging.exception("Error while disconnecting Lavalink nodes during shutdown")

        service = getattr(cog, "lavalink_service", None)
        if isinstance(service, LavalinkService):
            try:
                await service.stop()
            except Exception:
                logging.exception("Error while stopping Lavalink service during shutdown")

        webradio_cog = self.get_cog("webradio")
        webradio_shutdown = getattr(webradio_cog, "shutdown", None)
        if callable(webradio_shutdown):
            try:
                result = webradio_shutdown()
                if inspect.isawaitable(result):
                    await result
            except Exception:
                logging.exception("Error while stopping WebRadio cog during shutdown")

        try:
            await db.dispose()
        except Exception:
            logging.exception("Error while disposing database engine")

        await super().close()

    @staticmethod
    def get_needed_permissions() -> Permissions:
        """Get minimum permissions needed for bare functionalities."""
        perms = Permissions.none()

        perms.view_channel = True
        perms.send_messages = True
        perms.send_messages_in_threads = True
        perms.embed_links = True
        perms.attach_files = True
        perms.use_external_emojis = True
        perms.use_external_stickers = True
        perms.connect = True
        perms.speak = True
        perms.use_voice_activation = True
        perms.manage_channels = True

        return perms

    async def _change_presence(self) -> None:
        """Set up nameless status."""
        await self.change_presence(
            status=discord.Status.do_not_disturb,
            activity=discord.Activity(type=ActivityType.watching, name="you"),
        )

    async def _register_commands(self) -> None:
        """Register all available commands."""
        logging.info("Registering commands...")

        loaded: list[str] = []
        skipped: list[str] = []
        failed: list[str] = []

        # gate jishaku behind dev mode
        if self.config.dev.enabled:
            try:
                await self.load_extension("jishaku")
                logging.info("Loaded extension: jishaku (dev mode)")
                loaded.append("jishaku")
            except Exception:
                logging.exception("Failed to load jishaku in dev mode")
                failed.append("jishaku")
        else:
            logging.info("Skipped extension: jishaku (dev mode disabled)")
            skipped.append("jishaku")

        command_package = nameless.command
        for _, module_name, _ in pkgutil.iter_modules(command_package.__path__, command_package.__name__ + "."):
            name = module_name.split(".")[-1]
            if name.startswith("_"):
                continue

            # a disabled module is never imported, which keeps optional heavy
            # dependencies (pomice, pyrogram) out of a disabled run
            if not self.config.is_cog_enabled(name):
                logging.info("Skipped extension: %s (disabled in config)", module_name)
                skipped.append(module_name)
                continue

            try:
                module = importlib.import_module(module_name)
                if hasattr(module, "setup") and callable(module.setup):
                    await self.load_extension(module_name)
                    logging.info("Loaded extension: %s", module_name)
                    loaded.append(module_name)
                else:
                    logging.debug("Skipped %s: no setup function found", module_name)
                    skipped.append(module_name)
            except Exception:
                logging.exception("Failed to load extension %s", module_name)
                failed.append(module_name)

        logging.info(
            "Command registration complete: %d loaded, %d skipped, %d failed",
            len(loaded),
            len(skipped),
            len(failed),
        )
