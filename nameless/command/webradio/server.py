"""Embedded aiohttp HTTP and SSE server for per-guild WebRadio streams."""

from __future__ import annotations

import asyncio
import contextlib
import html
import inspect
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Final

from aiohttp import web

from nameless.command.webradio.events import GuildEventBroadcaster
from nameless.command.webradio.hub import ListenerLimitError, WebRadioHubRegistry

logger = logging.getLogger("nameless.webradio.server")

STATIC_DIR: Final[Path] = Path(__file__).resolve().parent / "static"
TEMPLATES_DIR: Final[Path] = Path(__file__).resolve().parent / "templates"
TEMPLATE_PATH: Final[Path] = TEMPLATES_DIR / "index.html"
STATIONS_TEMPLATE_PATH: Final[Path] = TEMPLATES_DIR / "stations.html"
DEFAULT_SSE_KEEPALIVE_SECONDS: Final[float] = 15.0
DEFAULT_MAX_SSE_CLIENTS_PER_GUILD: Final[int] = 64

TokenValidator = Callable[[int, str], Awaitable[bool]]
PublicValidator = Callable[[int], Awaitable[bool] | bool]
StationGuildResolver = Callable[[], Awaitable[int | None] | int | None]
StationsProvider = Callable[[], Awaitable[list[dict[str, Any]]] | list[dict[str, Any]]]


async def _maybe_await[T](value: Awaitable[T] | T) -> T:
    if inspect.isawaitable(value):
        return await value
    return value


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
        public_validator: PublicValidator | None = None,
        station_guild_resolver: StationGuildResolver | None = None,
        stations_provider: StationsProvider | None = None,
        discovery_enabled: bool = True,
        max_sse_clients_per_guild: int = DEFAULT_MAX_SSE_CLIENTS_PER_GUILD,
        sse_keepalive_seconds: float = DEFAULT_SSE_KEEPALIVE_SECONDS,
    ) -> None:
        self._registry = registry
        self._token_validator = token_validator
        self._public_validator = public_validator
        self._station_guild_resolver = station_guild_resolver
        self._stations_provider = stations_provider
        self._discovery_enabled = discovery_enabled
        self._max_sse_clients_per_guild = max(1, max_sse_clients_per_guild)
        self._sse_keepalive_seconds = max(0.05, sse_keepalive_seconds)

        self._app = web.Application()
        self._app.router.add_get("/healthz", self._handle_healthz)
        self._app.router.add_static("/static", str(STATIC_DIR), show_index=False)
        self._app.router.add_get("/", self._handle_stations_page)
        self._app.router.add_get("/stations", self._handle_stations_page)
        self._app.router.add_get("/api/stations", self._handle_api_stations)
        self._app.router.add_get("/live", self._handle_live_index)
        self._app.router.add_get("/live/stream", self._handle_live_stream)
        self._app.router.add_get("/live/events", self._handle_live_events)
        self._app.router.add_get("/live/np", self._handle_live_now_playing)
        self._app.router.add_get("/public/{guild_id}", self._handle_public_index)
        self._app.router.add_get("/public/{guild_id}/stream", self._handle_public_stream)
        self._app.router.add_get("/public/{guild_id}/events", self._handle_public_events)
        self._app.router.add_get("/public/{guild_id}/np", self._handle_public_now_playing)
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

    async def _authorize(self, request: web.Request) -> int:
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

    async def _authorize_public_guild(self, request: web.Request) -> int:
        guild_id = _parse_guild_id(request)
        if guild_id is None:
            raise web.HTTPBadRequest(text="invalid guild id")
        if self._public_validator is None:
            raise web.HTTPNotFound(text="public stream unavailable")
        allowed = await _maybe_await(self._public_validator(guild_id))
        if not allowed:
            raise web.HTTPNotFound(text="public stream unavailable")
        return guild_id

    async def _authorize_live_station(self) -> int:
        if self._station_guild_resolver is None or self._public_validator is None:
            raise web.HTTPNotFound(text="live station unavailable")
        guild_id = await _maybe_await(self._station_guild_resolver())
        if guild_id is None or guild_id <= 0:
            raise web.HTTPNotFound(text="live station unavailable")
        allowed = await _maybe_await(self._public_validator(guild_id))
        if not allowed:
            raise web.HTTPNotFound(text="live station unavailable")
        return guild_id

    async def _handle_healthz(self, request: web.Request) -> web.Response:
        return web.Response(text="ok", content_type="text/plain")

    def _render_player_page(
        self,
        guild_id: int,
        *,
        auth_mode: str,
        route_prefix: str,
    ) -> web.Response:
        hub = self._registry.get_hub(guild_id)
        guild_name = html.escape(hub.state.guild_name or "Discord Voice", quote=True)
        template = TEMPLATE_PATH.read_text(encoding="utf-8")
        rendered = (
            template.replace("__GUILD_ID__", html.escape(str(guild_id), quote=True))
            .replace("__GUILD_NAME__", guild_name)
            .replace("__AUTH_MODE__", html.escape(auth_mode, quote=True))
            .replace("__STREAM_PATH__", html.escape(f"{route_prefix}/stream", quote=True))
            .replace("__EVENTS_PATH__", html.escape(f"{route_prefix}/events", quote=True))
            .replace("__NP_PATH__", html.escape(f"{route_prefix}/np", quote=True))
            .replace("__DIRECTORY_HIDDEN__", "" if self._discovery_enabled else " hidden")
        )
        return web.Response(
            text=rendered,
            content_type="text/html",
            headers={"Cache-Control": "no-store"},
        )

    def _serve_now_playing(self, guild_id: int) -> web.Response:
        hub = self._registry.get_hub(guild_id)
        payload: dict[str, Any] = hub.state.to_payload()
        return web.json_response(payload, headers={"Cache-Control": "no-store"})

    async def _serve_events(self, request: web.Request, guild_id: int) -> web.StreamResponse:
        hub = self._registry.get_hub(guild_id)
        if hub.broadcaster.subscriber_count >= self._max_sse_clients_per_guild:
            raise web.HTTPServiceUnavailable(
                text=f"Guild {guild_id} SSE client limit ({self._max_sse_clients_per_guild}) reached"
            )

        queue = hub.broadcaster.subscribe()
        response = web.StreamResponse(
            status=200,
            headers={
                "Content-Type": "text/event-stream",
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )
        try:
            await response.prepare(request)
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

    async def _serve_stream(self, request: web.Request, guild_id: int) -> web.StreamResponse:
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
        try:
            await response.prepare(request)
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

    async def _handle_index(self, request: web.Request) -> web.Response:
        guild_id = await self._authorize(request)
        return self._render_player_page(guild_id, auth_mode="token", route_prefix=f"/r/{guild_id}")

    async def _handle_now_playing(self, request: web.Request) -> web.Response:
        guild_id = await self._authorize(request)
        return self._serve_now_playing(guild_id)

    async def _handle_events(self, request: web.Request) -> web.StreamResponse:
        guild_id = await self._authorize(request)
        return await self._serve_events(request, guild_id)

    async def _handle_stream(self, request: web.Request) -> web.StreamResponse:
        guild_id = await self._authorize(request)
        return await self._serve_stream(request, guild_id)

    async def _handle_public_index(self, request: web.Request) -> web.Response:
        guild_id = await self._authorize_public_guild(request)
        return self._render_player_page(guild_id, auth_mode="public", route_prefix=f"/public/{guild_id}")

    async def _handle_public_now_playing(self, request: web.Request) -> web.Response:
        guild_id = await self._authorize_public_guild(request)
        return self._serve_now_playing(guild_id)

    async def _handle_public_events(self, request: web.Request) -> web.StreamResponse:
        guild_id = await self._authorize_public_guild(request)
        return await self._serve_events(request, guild_id)

    async def _handle_public_stream(self, request: web.Request) -> web.StreamResponse:
        guild_id = await self._authorize_public_guild(request)
        return await self._serve_stream(request, guild_id)

    async def _handle_live_index(self, request: web.Request) -> web.Response:
        guild_id = await self._authorize_live_station()
        return self._render_player_page(guild_id, auth_mode="public", route_prefix="/live")

    async def _handle_live_now_playing(self, request: web.Request) -> web.Response:
        guild_id = await self._authorize_live_station()
        return self._serve_now_playing(guild_id)

    async def _handle_live_events(self, request: web.Request) -> web.StreamResponse:
        guild_id = await self._authorize_live_station()
        return await self._serve_events(request, guild_id)

    async def _handle_live_stream(self, request: web.Request) -> web.StreamResponse:
        guild_id = await self._authorize_live_station()
        return await self._serve_stream(request, guild_id)

    async def _handle_stations_page(self, request: web.Request) -> web.Response:
        if not self._discovery_enabled:
            raise web.HTTPNotFound(text="station discovery disabled")
        rendered = STATIONS_TEMPLATE_PATH.read_text(encoding="utf-8")
        return web.Response(
            text=rendered,
            content_type="text/html",
            headers={"Cache-Control": "no-store"},
        )

    async def _handle_api_stations(self, request: web.Request) -> web.Response:
        if not self._discovery_enabled:
            raise web.HTTPNotFound(text="station discovery disabled")
        stations = await _maybe_await(self._stations_provider()) if self._stations_provider is not None else []
        return web.json_response({"stations": stations}, headers={"Cache-Control": "no-store"})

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
