"""WebRadio Ogg/Opus streaming package."""

from __future__ import annotations

from nameless.command.webradio.cog import REQUIRES_FULL_RESTART, WebRadioCog, setup, teardown

__all__ = [
    "REQUIRES_FULL_RESTART",
    "WebRadioCog",
    "setup",
    "teardown",
]
