import importlib
import logging
import os
import pkgutil
from datetime import UTC, datetime
from typing import override

import discord
from discord import ActivityType, Permissions
from discord.ext import commands

import nameless.command
from nameless.config import NamelessConfig, load_config, nameless_config
from nameless.custom.cache import nameless_cache
from nameless.db import db

__all__ = ["Nameless"]


class Nameless(commands.Bot):
    """Customized Discord instance, or so called, nameless* bot."""

    def __init__(self, *args: object, config: NamelessConfig | None = None, **kwargs: object) -> None:
        self.config: NamelessConfig = config or load_config()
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
        self.config.runtime.is_shutting_down = False
        nameless_config.runtime.is_shutting_down = False

    @override
    async def setup_hook(self) -> None:
        await db.init()
        nameless_cache.populate_from_persistence()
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
        self.config.nameless.start_time = self.start_time
        nameless_config.nameless.start_time = self.start_time

    # @override
    # async def on_command_error(self, context: commands.Context[Self], exception: commands.errors.CommandError):
    #     if isinstance(exception, MusicError):
    #         return
    #     logging.error("Something went wrong.", exc_info=exception)
    #     await context.send(
    #         "Something went wrong during command execution, " + "please notify us on GitHub issue if needed."
    #     )

    def start_bot(self, *, is_debug: bool = False) -> None:
        """Start the bot."""
        logging.info(f"This bot will now start in {'debug' if is_debug else 'production'} mode.")
        self.run(os.getenv("TOKEN", ""), log_handler=None)

    @override
    async def close(self) -> None:
        logging.warning("Shutting down...")
        self.is_shutting_down = True
        self.config.runtime.is_shutting_down = True
        nameless_config.runtime.is_shutting_down = True

        try:
            await db.dispose()
        except Exception:
            logging.exception("Error while disposing database engine")

        try:
            nameless_cache.yank_to_persistence()
        except Exception:
            logging.exception("Error while saving cache to persistence")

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
