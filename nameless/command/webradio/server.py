"""Embedded aiohttp HTTP and SSE server for per-guild WebRadio streams."""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Final

from aiohttp import web

from nameless.command.webradio.events import GuildEventBroadcaster
from nameless.command.webradio.hub import ListenerLimitError, WebRadioHubRegistry

logger = logging.getLogger("nameless.webradio.server")

STATIC_DIR: Final[Path] = Path(__file__).resolve().parent / "static"
TEMPLATE_PATH: Final[Path] = Path(__file__).resolve().parent / "templates" / "index.html"
DEFAULT_SSE_KEEPALIVE_SECONDS: Final[float] = 15.0

TokenValidator = Callable[[int, str], Awaitable[bool]]


def _extract_token(request: web.Request) -> str:
    query_token = request.query.get("token", "").strip()
    if query_token:
        return query_token

    auth_header = request.headers.get("Authorization", "").strip()
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return ""


def _parse_guild_id(request: web.Request) -> int | None:
    raw_guild_id = request.match_info.get("guild_id", "")
    if not raw_guild_id.isdigit():
        return None
    guild_id = int(raw_guild_id)
    return guild_id if guild_id > 0 else None


class WebRadioHttpServer:
    """Serves read-only WebRadio HTML UI, chunked Ogg/Opus streams, and SSE events."""

    def __init__(
        self,
        registry: WebRadioHubRegistry,
        *,
        token_validator: TokenValidator,
        sse_keepalive_seconds: float = DEFAULT_SSE_KEEPALIVE_SECONDS,
    ) -> None:
        self._registry = registry
        self._token_validator = token_validator
        self._sse_keepalive_seconds = max(0.05, sse_keepalive_seconds)

        self._app = web.Application()
        self._app.router.add_get("/healthz", self._handle_healthz)
        self._app.router.add_static("/static", str(STATIC_DIR), show_index=False)
        self._app.router.add_get("/r/{guild_id}", self._handle_index)
        self._app.router.add_get("/r/{guild_id}/stream", self._handle_stream)
        self._app.router.add_get("/r/{guild_id}/events", self._handle_events)
        self._app.router.add_get("/r/{guild_id}/np", self._handle_now_playing)

        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._bound_port: int | None = None

    @property
    def app(self) -> web.Application:
        return self._app

    @property
    def bound_port(self) -> int | None:
        return self._bound_port

    async def _authorize(self, request: web.Request) -> int | None:
        guild_id = _parse_guild_id(request)
        if guild_id is None:
            raise web.HTTPBadRequest(text="invalid guild id")

        token = _extract_token(request)
        if not token:
            raise web.HTTPUnauthorized(text="unauthorized")

        allowed = await self._token_validator(guild_id, token)
        if not allowed:
            raise web.HTTPUnauthorized(text="unauthorized")
        return guild_id

    async def _handle_healthz(self, request: web.Request) -> web.Response:
        return web.Response(text="ok", content_type="text/plain")

    async def _handle_index(self, request: web.Request) -> web.Response:
        guild_id = await self._authorize(request)
        assert guild_id is not None

        hub = self._registry.get_hub(guild_id)
        guild_name = html.escape(hub.state.guild_name or "Discord Voice")
        template = TEMPLATE_PATH.read_text(encoding="utf-8")
        rendered = template.replace("__GUILD_ID__", str(guild_id)).replace("__GUILD_NAME__", guild_name)
        return web.Response(
            text=rendered,
            content_type="text/html",
            headers={"Cache-Control": "no-store"},
        )

    async def _handle_now_playing(self, request: web.Request) -> web.Response:
        guild_id = await self._authorize(request)
        assert guild_id is not None

        hub = self._registry.get_hub(guild_id)
        payload: dict[str, Any] = hub.state.to_payload()
        return web.json_response(payload, headers={"Cache-Control": "no-store"})

    async def _handle_events(self, request: web.Request) -> web.StreamResponse:
        guild_id = await self._authorize(request)
        assert guild_id is not None

        hub = self._registry.get_hub(guild_id)
        response = web.StreamResponse(
            status=200,
            headers={
                "Content-Type": "text/event-stream",
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )
        await response.prepare(request)

        queue = hub.broadcaster.subscribe()
        try:
            initial = GuildEventBroadcaster.format_sse("state", hub.state.to_payload())
            await response.write(initial)

            while True:
                try:
                    event = await asyncio.wait_for(
                        queue.get(),
                        timeout=self._sse_keepalive_seconds,
                    )
                    if event is None:
                        break
                    event_name, payload = event
                    await response.write(GuildEventBroadcaster.format_sse(event_name, payload))
                except TimeoutError:
                    await response.write(b": keepalive\n\n")
        except (asyncio.CancelledError, ConnectionResetError, BrokenPipeError):
            pass
        finally:
            hub.broadcaster.unsubscribe(queue)

        return response

    async def _handle_stream(self, request: web.Request) -> web.StreamResponse:
        guild_id = await self._authorize(request)
        assert guild_id is not None

        hub = self._registry.get_hub(guild_id)
        try:
            subscription, ogg_headers = hub.add_listener()
        except ListenerLimitError as exc:
            raise web.HTTPServiceUnavailable(text=str(exc)) from exc

        response = web.StreamResponse(
            status=200,
            headers={
                "Content-Type": "audio/ogg",
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )
        await response.prepare(request)

        try:
            await response.write(ogg_headers)
            while True:
                page = await subscription.queue.get()
                if page is None:
                    break
                await response.write(page)
        except (asyncio.CancelledError, ConnectionResetError, BrokenPipeError):
            pass
        finally:
            hub.remove_listener(subscription.listener_id)

        return response

    async def start(self, host: str = "127.0.0.1", port: int = 8080) -> int:
        if self._runner is not None:
            return self._bound_port or port

        # disable default aiohttp access_log so token query strings never enter logs
        self._runner = web.AppRunner(self._app, access_log=None)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, host=host, port=port)
        await self._site.start()

        addresses = self._runner.addresses
        resolved_port = int(addresses[0][1]) if addresses else port
        self._bound_port = resolved_port
        logger.info("WebRadio HTTP server listening on http://%s:%d", host, resolved_port)
        return resolved_port

    async def stop(self) -> None:
        runner = self._runner
        self._runner = None
        self._site = None
        self._bound_port = None
        if runner is not None:
            with contextlib.suppress(Exception):
                await runner.cleanup()
            logger.info("Stopped WebRadio HTTP server")
