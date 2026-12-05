"""Lavalink v4 resumable Pomice node subclass."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from typing import Any, cast, override

import pomice
from pomice.exceptions import NodeConnectionFailure
from pomice.utils import ExponentialBackoff
from websockets import exceptions as ws_exceptions

__all__ = ["ResumableNode"]

logger = logging.getLogger(__name__)


def _parse_frame_stats(raw: object) -> dict[str, int] | None:
    """Extract integer frameStats fields from a Lavalink stats payload."""
    if not isinstance(raw, dict):
        return None

    frame_dict = cast("dict[str, object]", raw)
    parsed: dict[str, int] = {}
    for key in ("sent", "nulled", "deficit"):
        value = frame_dict.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            parsed[key] = int(value)
    return parsed or None


class ResumableNode(pomice.Node):
    """Pomice node that sends Lavalink v4 Session-Id on reconnect and preserves resumable players."""

    _frame_stats: dict[str, int] | None = None
    _disconnecting: bool = False

    @property
    def frame_stats(self) -> dict[str, int] | None:
        """Return the latest Lavalink frameStats payload cached from stats frames."""
        return self._frame_stats

    def _is_stopping(self) -> bool:
        """Return whether this node or its owning bot is intentionally shutting down."""
        return self._disconnecting or getattr(self._bot, "is_shutting_down", False) is True

    def _can_resume(self) -> bool:
        """Return whether Lavalink v4 session resumption is active for this node."""
        return (
            bool(self._resume_key) and self._resume_timeout > 0 and bool(self._session_id) and self._version.major >= 4
        )

    @override
    async def connect(self, *, reconnect: bool = False) -> pomice.Node:
        """Connect to Lavalink, sending Session-Id on v4 reconnects when resuming is enabled."""
        self._disconnecting = False
        previous_headers = self._headers
        if reconnect and self._can_resume() and self._session_id is not None:
            self._headers = {**self._headers, "Session-Id": self._session_id}
            logger.info(
                "Reconnecting to Lavalink node %s with Session-Id %s",
                self._identifier,
                self._session_id,
            )

        try:
            return await super().connect(reconnect=reconnect)
        finally:
            self._headers = previous_headers

    @override
    async def disconnect(self) -> None:
        """Stop the listener before closing the websocket so teardown does not log a false reconnect."""
        self._disconnecting = True
        task = getattr(self, "_task", None)
        if isinstance(task, asyncio.Task) and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await super().disconnect()

    @override
    async def _handle_ws_msg(self, data: dict[str, Any]) -> None:
        """Handle Lavalink websocket messages, caching frameStats and reconciling ready/resume."""
        op = data.get("op")
        if op == "stats":
            self._frame_stats = _parse_frame_stats(data.get("frameStats"))
            await super()._handle_ws_msg(data)
            return

        if op != "ready":
            await super()._handle_ws_msg(data)
            return

        had_session = self._session_id is not None
        resumed = bool(data.get("resumed", False))
        await super()._handle_ws_msg(data)

        if resumed:
            logger.info(
                "Resumed Lavalink session %s on node %s (%d active player(s))",
                self._session_id,
                self._identifier,
                self.player_count,
            )
            for player in list(self._players.values()):
                await player._refresh_endpoint_uri(self._session_id)
        elif had_session and self.player_count > 0:
            logger.warning(
                "Lavalink node %s started fresh session %s instead of resuming; cleaning up %d stale player(s)",
                self._identifier,
                self._session_id,
                self.player_count,
            )
            for player in list(self._players.values()):
                self._loop.create_task(player.destroy())

    @override
    async def _listen(self) -> None:
        """Listen for Lavalink websocket frames and reconnect without destroying resumable players."""
        backoff = ExponentialBackoff(base=7)
        while True:
            try:
                msg = await self._websocket.recv()
                data = json.loads(msg)
                if self._log:
                    self._log.debug("Received raw websocket message %s", msg)
                self._loop.create_task(self._handle_ws_msg(data=data))
            except ws_exceptions.ConnectionClosed:
                self._available = False
                if self._is_stopping():
                    return

                can_resume = self._can_resume()

                if not can_resume and self.player_count > 0:
                    for player in list(self._players.values()):
                        self._loop.create_task(player.destroy())

                if self._fallback and not can_resume:
                    self._loop.create_task(self._handle_node_switch())

                with contextlib.suppress(Exception):
                    await self._websocket.close()

                while not self.is_connected:
                    if self._is_stopping():
                        return
                    retry = backoff.delay()
                    logger.warning(
                        "Lost websocket connection to Lavalink node %s (resumable=%s); reconnecting in %.1fs",
                        self._identifier,
                        can_resume,
                        retry,
                    )
                    await asyncio.sleep(retry)
                    if self._is_stopping():
                        return
                    try:
                        await self.connect(reconnect=True)
                    except NodeConnectionFailure:
                        logger.warning("Reconnect attempt to Lavalink node %s failed; retrying", self._identifier)

                backoff = ExponentialBackoff(base=7)
