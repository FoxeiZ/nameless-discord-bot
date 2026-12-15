"""Authenticated localhost WebSocket receiver for LavaRadio plugin packets."""

from __future__ import annotations

import hmac
import logging
import struct
from typing import TYPE_CHECKING, Final

import aiohttp
from aiohttp import web

if TYPE_CHECKING:
    from nameless.command.webradio.hub import WebRadioHubRegistry

logger = logging.getLogger("nameless.webradio.ws")

FRAME_HEADER_STRUCT: Final[struct.Struct] = struct.Struct(">QB")
MSG_OPUS: Final[int] = 0x01
MSG_RESET: Final[int] = 0x02
AUTH_HEADER: Final[str] = "X-LavaRadio-Secret"


class WebRadioWsReceiver:
    """Receives framed Opus and control messages from Lavalink over localhost WebSocket."""

    def __init__(self, registry: WebRadioHubRegistry, *, ws_secret: str = "") -> None:
        self._registry = registry
        self._ws_secret = ws_secret
        self._app = web.Application()
        self._app.router.add_get("/lavaradio", self._handle_ws)
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._bound_port: int | None = None

    @property
    def app(self) -> web.Application:
        return self._app

    @property
    def bound_port(self) -> int | None:
        return self._bound_port

    def _is_authorized(self, request: web.Request) -> bool:
        if not self._ws_secret:
            return True
        provided = request.headers.get(AUTH_HEADER, "")
        return bool(provided) and hmac.compare_digest(provided, self._ws_secret)

    async def _handle_ws(self, request: web.Request) -> web.StreamResponse:
        if not self._is_authorized(request):
            logger.warning("Rejected unauthorized LavaRadio WebSocket connection from %s", request.remote)
            return web.Response(status=401, text="unauthorized")

        ws = web.WebSocketResponse(max_msg_size=65_536)
        await ws.prepare(request)
        logger.info("Accepted LavaRadio plugin WebSocket connection from %s", request.remote)

        try:
            async for msg in ws:
                if msg.type is aiohttp.WSMsgType.BINARY:
                    self._dispatch_frame(msg.data)
                elif msg.type is aiohttp.WSMsgType.ERROR:
                    logger.warning("LavaRadio WebSocket error: %s", ws.exception())
                    break
        finally:
            logger.info("Closed LavaRadio plugin WebSocket connection")

        return ws

    def _dispatch_frame(self, data: bytes) -> None:
        if len(data) < FRAME_HEADER_STRUCT.size:
            logger.debug("Ignored truncated LavaRadio frame (%d bytes)", len(data))
            return

        guild_id, msg_type = FRAME_HEADER_STRUCT.unpack_from(data, 0)
        payload = data[FRAME_HEADER_STRUCT.size :]

        if msg_type == MSG_OPUS:
            if payload:
                self._registry.push_opus(guild_id, payload)
        elif msg_type == MSG_RESET:
            self._registry.reset_guild(guild_id)
        else:
            logger.debug("Ignored unknown LavaRadio message type: %s", msg_type)

    async def start(self, host: str = "127.0.0.1", port: int = 8765) -> int:
        if self._runner is not None:
            return self._bound_port or port

        self._runner = web.AppRunner(self._app, access_log=None)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, host=host, port=port)
        await self._site.start()

        addresses = self._runner.addresses
        resolved_port = int(addresses[0][1]) if addresses else port
        self._bound_port = resolved_port
        logger.info("WebRadio WS receiver listening on ws://%s:%d/lavaradio", host, resolved_port)
        return resolved_port

    async def stop(self) -> None:
        runner = self._runner
        self._runner = None
        self._site = None
        self._bound_port = None
        if runner is not None:
            await runner.cleanup()
            logger.info("Stopped WebRadio WS receiver")
