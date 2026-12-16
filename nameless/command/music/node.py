"""Lavalink v4 resumable Pomice node subclass."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import random
import time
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
    _max_resume_attempts_before_failover: int = 2
    _ready_event: asyncio.Event | None = None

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

    def _has_connected_fallback_node(self) -> bool:
        """Return whether another connected node in the pool can take failed-over players."""
        nodes = getattr(self.pool, "_nodes", None)
        if not isinstance(nodes, dict):
            return False
        return any(
            node is not self and getattr(node, "is_connected", False) is True
            for node in cast("dict[object, object]", nodes).values()
        )

    @override
    async def _handle_node_switch(self) -> None:
        """Move active players to another connected node and destroy idle ones safely."""
        nodes = [
            node
            for node in cast("dict[str, pomice.Node]", getattr(self.pool, "_nodes", {})).values()
            if node is not self and getattr(node, "is_connected", False) is True
        ]
        if not nodes:
            logger.warning("Cannot fail over from node %s: no other connected Lavalink nodes", self._identifier)
            return

        new_node = random.choice(nodes)  # noqa: S311  node selection for failover does not require CSPRNG
        logger.warning(
            "Failing over %d player(s) from node %s to node %s",
            self.player_count,
            self._identifier,
            new_node._identifier,
        )
        for player in list(self._players.values()):
            if player.current is not None:
                await player._swap_node(new_node=new_node)
            else:
                await player.destroy()

        await self.disconnect()

    async def wait_until_session_ready(self, timeout: float = 10.0) -> str | None:
        """Wait for Lavalink's initial ``ready`` websocket frame to populate ``_session_id``."""
        if self._session_id is not None:
            return self._session_id
        ready_event = self._ready_event
        if ready_event is None:
            return self._session_id
        try:
            await asyncio.wait_for(ready_event.wait(), timeout=timeout)
        except TimeoutError:
            logger.warning(
                "Timed out after %.1fs waiting for Lavalink ready frame on node %s",
                timeout,
                self._identifier,
            )
        return self._session_id

    @override
    async def connect(self, *, reconnect: bool = False) -> pomice.Node:
        """Connect to Lavalink, sending Session-Id on v4 reconnects when resuming is enabled."""
        self._disconnecting = False
        if not reconnect or self._session_id is None:
            self._ready_event = asyncio.Event()
        elif self._ready_event is None:
            self._ready_event = asyncio.Event()
            self._ready_event.set()
        previous_headers = self._headers
        if reconnect and self._can_resume() and self._session_id is not None:
            self._headers = {**self._headers, "Session-Id": self._session_id}
            logger.info(
                "Reconnecting to Lavalink node %s with Session-Id %s",
                self._identifier,
                self._session_id,
            )

        try:
            node = await super().connect(reconnect=reconnect)
            # pomice.Node.connect() returns before _listen() receives the Lavalink ready op; wait when active
            if self._session_id is None and isinstance(getattr(self, "_task", None), asyncio.Task):
                await self.wait_until_session_ready()
            return node
        finally:
            self._headers = previous_headers

    @override
    async def disconnect(self) -> None:
        """Stop the listener before closing the websocket so teardown does not log a false reconnect."""
        self._disconnecting = True
        current_task = asyncio.current_task()
        task = getattr(self, "_task", None)
        if isinstance(task, asyncio.Task) and task is not current_task and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

        if task is None or task is current_task:
            for player in list(self._players.values()):
                await player.destroy()
            ws = getattr(self, "_websocket", None)
            if ws is not None:
                with contextlib.suppress(Exception):
                    await ws.close()
            session = getattr(self, "_session", None)
            if session is not None:
                with contextlib.suppress(Exception):
                    await session.close()
            nodes = getattr(self.pool, "_nodes", None)
            if isinstance(nodes, dict):
                cast("dict[str, object]", nodes).pop(self._identifier, None)
            self._available = False
            return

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
        if self._ready_event is not None:
            self._ready_event.set()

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
        elif self.player_count > 0 and self._session_id is not None:
            for player in list(self._players.values()):
                await player._refresh_endpoint_uri(self._session_id)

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

                if not can_resume:
                    if self._fallback and self._has_connected_fallback_node():
                        await self._handle_node_switch()
                        return
                    if self.player_count > 0:
                        for player in list(self._players.values()):
                            self._loop.create_task(player.destroy())

                with contextlib.suppress(Exception):
                    await self._websocket.close()

                failed_attempts = 0
                drop_started = time.monotonic()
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
                        failed_attempts += 1
                        elapsed = time.monotonic() - drop_started
                        if (
                            self._fallback
                            and self._has_connected_fallback_node()
                            and (
                                failed_attempts >= self._max_resume_attempts_before_failover
                                or (can_resume and elapsed >= self._resume_timeout)
                            )
                        ):
                            logger.warning(
                                "Reconnect attempts (%d) failed on node %s; switching to fallback node",
                                failed_attempts,
                                self._identifier,
                            )
                            await self._handle_node_switch()
                            return
                        logger.warning("Reconnect attempt to Lavalink node %s failed; retrying", self._identifier)

                backoff = ExponentialBackoff(base=7)
