"""Music playback command package entrypoint."""

from __future__ import annotations

from nameless.command.music.cog import MusicCommands, setup, teardown
from nameless.command.music.node import ResumableNode
from nameless.command.music.telemetry import collect_node_telemetry

__all__ = [
    "REQUIRES_FULL_RESTART",
    "MusicCommands",
    "ResumableNode",
    "collect_node_telemetry",
    "setup",
    "teardown",
]

REQUIRES_FULL_RESTART = True
