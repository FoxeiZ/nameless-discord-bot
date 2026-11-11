# ruff: noqa: E402

from dotenv import find_dotenv, load_dotenv

find_dotenv(raise_error_if_not_found=True)
load_dotenv()

import logging

import discord
from nameless.config import load_config

from nameless import Nameless

config = load_config()

discord.utils.setup_logging(level=logging.DEBUG if config.dev.debug else logging.INFO)
logging.getLogger().name = "nameless"

Nameless(config=config).start_bot(is_debug=config.dev.debug)
