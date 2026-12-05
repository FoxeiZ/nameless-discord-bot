# ruff: noqa: E402

from dotenv import find_dotenv, load_dotenv

find_dotenv(raise_error_if_not_found=True)
load_dotenv()

import logging

import discord
from nameless.config import nameless_config

from nameless import Nameless

# the module level instance is the single source of truth, so construct it exactly once
discord.utils.setup_logging(level=logging.DEBUG if nameless_config.dev.debug else logging.INFO)
logging.getLogger().name = "nameless"

Nameless(config=nameless_config).start_bot(is_debug=nameless_config.dev.debug)
