from __future__ import annotations

import asyncio
import contextlib
import hmac
import html
import inspect
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, cast

import httpx
from aiohttp import web

from nameless.command.webradio.auth import (
    OAUTH_STATE_COOKIE_NAME,
    OAUTH_STATE_TTL_SECONDS,
    SESSION_COOKIE_NAME,
    ActionCooldownLimiter,
    ControlPermissionResult,
    DiscordCodeExchanger,
    SessionUser,
    build_discord_authorize_url,
    decode_oauth_state_cookie,
    decode_session_cookie,
    encode_oauth_state_cookie,
    encode_session_cookie,
    exchange_discord_code,
    is_secure_request,
    sanitize_next_path,
    verify_same_origin,
)
from nameless.command.webradio.events import GuildEventBroadcaster
from nameless.command.webradio.hub import ListenerLimitError, WebRadioHubRegistry

logger = logging.getLogger("nameless.webradio.server")

STATIC_DIR: Final[Path] = Path(__file__).resolve().parent / "static"
TEMPLATES_DIR: Final[Path] = Path(__file__).resolve().parent / "templates"
TEMPLATE_PATH: Final[Path] = TEMPLATES_DIR / "index.html"
STATIONS_TEMPLATE_PATH: Final[Path] = TEMPLATES_DIR / "stations.html"
DEFAULT_SSE_KEEPALIVE_SECONDS: Final[float] = 15.0
DEFAULT_MAX_SSE_CLIENTS_PER_GUILD: Final[int] = 64
LIVE_STATION_DISPLAY_NAME: Final[str] = "Radio Station"


@dataclass(frozen=True, slots=True)
class OAuthRuntimeSettings:
    client_id: str
    client_secret: str
    session_secret: str
    redirect_uri: str
    default_origin: str
    public_base_url: str
    session_ttl_seconds: int = 604800
    action_cooldown_seconds: float = 0.75

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret and self.session_secret)

    def resolve_redirect_uri(self) -> str:
        explicit = self.redirect_uri.strip()
        if explicit:
            return explicit
        return f"{self.default_origin.rstrip('/')}/auth/discord/callback"


class ControlActionError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


TokenValidator = Callable[[int, str], Awaitable[bool]]
PublicValidator = Callable[[int], Awaitable[bool] | bool]
StationGuildResolver = Callable[[], Awaitable[int | None] | int | None]
StationsProvider = Callable[[], Awaitable[list[dict[str, Any]]] | list[dict[str, Any]]]
OAuthSettingsProvider = Callable[[], OAuthRuntimeSettings]
PermissionChecker = Callable[[int, SessionUser | None], Awaitable[ControlPermissionResult]]
ControlHandler = Callable[[int, SessionUser, dict[str, Any]], Awaitable[dict[str, Any]]]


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
        oauth_settings_provider: OAuthSettingsProvider | None = None,
        permission_checker: PermissionChecker | None = None,
        control_handler: ControlHandler | None = None,
        code_exchanger: DiscordCodeExchanger = exchange_discord_code,
    ) -> None:
        self._registry = registry
        self._token_validator = token_validator
        self._public_validator = public_validator
        self._station_guild_resolver = station_guild_resolver
        self._stations_provider = stations_provider
        self._discovery_enabled = discovery_enabled
        self._max_sse_clients_per_guild = max(1, max_sse_clients_per_guild)
        self._sse_keepalive_seconds = max(0.05, sse_keepalive_seconds)
        self._oauth_settings_provider = oauth_settings_provider
        self._permission_checker = permission_checker
        self._control_handler = control_handler
        self._code_exchanger = code_exchanger
        self._cooldown_limiter = ActionCooldownLimiter()

        self._app = web.Application()
        self._app.router.add_get("/healthz", self._handle_healthz)
        self._app.router.add_static("/static", str(STATIC_DIR), show_index=False)
        self._app.router.add_get("/auth/login", self._handle_auth_login)
        self._app.router.add_get("/auth/discord/callback", self._handle_auth_callback)
        self._app.router.add_post("/auth/logout", self._handle_auth_logout)
        self._app.router.add_get("/", self._handle_stations_page)
        self._app.router.add_get("/stations", self._handle_stations_page)
        self._app.router.add_get("/api/stations", self._handle_api_stations)
        self._app.router.add_get("/live", self._handle_live_index)
        self._app.router.add_get("/live/stream", self._handle_live_stream)
        self._app.router.add_get("/live/events", self._handle_live_events)
        self._app.router.add_get("/live/np", self._handle_live_now_playing)
        self._app.router.add_get("/live/auth", self._handle_live_auth)
        self._app.router.add_post("/live/control", self._handle_live_control)
        self._app.router.add_get("/public/{guild_id}", self._handle_public_index)
        self._app.router.add_get("/public/{guild_id}/stream", self._handle_public_stream)
        self._app.router.add_get("/public/{guild_id}/events", self._handle_public_events)
        self._app.router.add_get("/public/{guild_id}/np", self._handle_public_now_playing)
        self._app.router.add_get("/public/{guild_id}/auth", self._handle_public_auth)
        self._app.router.add_post("/public/{guild_id}/control", self._handle_public_control)
        self._app.router.add_get("/r/{guild_id}", self._handle_index)
        self._app.router.add_get("/r/{guild_id}/stream", self._handle_stream)
        self._app.router.add_get("/r/{guild_id}/events", self._handle_events)
        self._app.router.add_get("/r/{guild_id}/np", self._handle_now_playing)
        self._app.router.add_get("/r/{guild_id}/auth", self._handle_auth)
        self._app.router.add_post("/r/{guild_id}/control", self._handle_control)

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
        guild_name_override: str | None = None,
    ) -> web.Response:
        hub = self._registry.get_hub(guild_id)
        display_name = guild_name_override or hub.state.guild_name or "Discord Voice"
        guild_name = html.escape(display_name, quote=True)
        template = TEMPLATE_PATH.read_text(encoding="utf-8")
        rendered = (
            template.replace("__GUILD_ID__", html.escape(str(guild_id), quote=True))
            .replace("__GUILD_NAME__", guild_name)
            .replace("__AUTH_MODE__", html.escape(auth_mode, quote=True))
            .replace("__STREAM_PATH__", html.escape(f"{route_prefix}/stream", quote=True))
            .replace("__EVENTS_PATH__", html.escape(f"{route_prefix}/events", quote=True))
            .replace("__NP_PATH__", html.escape(f"{route_prefix}/np", quote=True))
            .replace("__AUTH_PATH__", html.escape(f"{route_prefix}/auth", quote=True))
            .replace("__CONTROL_PATH__", html.escape(f"{route_prefix}/control", quote=True))
            .replace("__DIRECTORY_HIDDEN__", "" if self._discovery_enabled else " hidden")
        )
        return web.Response(
            text=rendered,
            content_type="text/html",
            headers={"Cache-Control": "no-store"},
        )

    def _serve_now_playing(self, guild_id: int, *, guild_name_override: str | None = None) -> web.Response:
        hub = self._registry.get_hub(guild_id)
        payload: dict[str, Any] = hub.state.to_payload()
        if guild_name_override is not None:
            payload["guild_name"] = guild_name_override
        return web.json_response(payload, headers={"Cache-Control": "no-store"})

    async def _serve_events(
        self,
        request: web.Request,
        guild_id: int,
        *,
        guild_name_override: str | None = None,
    ) -> web.StreamResponse:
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
            initial_payload = hub.state.to_payload()
            if guild_name_override is not None:
                initial_payload["guild_name"] = guild_name_override
            initial = GuildEventBroadcaster.format_sse("state", initial_payload)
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
                    if guild_name_override is not None and "guild_name" in payload:
                        payload = {**payload, "guild_name": guild_name_override}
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

    def _get_oauth_settings(self) -> OAuthRuntimeSettings | None:
        if self._oauth_settings_provider is None:
            return None
        return self._oauth_settings_provider()

    def _read_session_user(self, request: web.Request) -> SessionUser | None:
        settings = self._get_oauth_settings()
        if settings is None or not settings.session_secret:
            return None
        return decode_session_cookie(
            request.cookies.get(SESSION_COOKIE_NAME),
            secret=settings.session_secret,
        )

    async def _handle_auth_login(self, request: web.Request) -> web.Response:
        settings = self._get_oauth_settings()
        if settings is None or not settings.configured:
            raise web.HTTPServiceUnavailable(text="Discord OAuth2 is not configured")

        next_path = sanitize_next_path(request.query.get("next"))
        state_cookie_val, state_payload = encode_oauth_state_cookie(
            next_path=next_path,
            secret=settings.session_secret,
        )
        redirect_uri = settings.resolve_redirect_uri()
        authorize_url = build_discord_authorize_url(
            client_id=settings.client_id,
            redirect_uri=redirect_uri,
            state=state_payload.nonce,
        )
        resp = web.Response(status=302, headers={"Location": authorize_url, "Cache-Control": "no-store"})
        resp.set_cookie(
            OAUTH_STATE_COOKIE_NAME,
            state_cookie_val,
            httponly=True,
            samesite="Lax",
            secure=is_secure_request(request, public_base_url=settings.public_base_url),
            max_age=OAUTH_STATE_TTL_SECONDS,
            path="/",
        )
        return resp

    async def _handle_auth_callback(self, request: web.Request) -> web.Response:
        settings = self._get_oauth_settings()
        if settings is None or not settings.configured:
            raise web.HTTPServiceUnavailable(text="Discord OAuth2 is not configured")

        state_payload = decode_oauth_state_cookie(
            request.cookies.get(OAUTH_STATE_COOKIE_NAME),
            secret=settings.session_secret,
        )
        if request.query.get("error"):
            safe_next = state_payload.next_path if state_payload is not None else "/"
            resp = web.Response(status=302, headers={"Location": safe_next, "Cache-Control": "no-store"})
            resp.del_cookie(OAUTH_STATE_COOKIE_NAME, path="/")
            return resp

        code = request.query.get("code", "").strip()
        state_param = request.query.get("state", "").strip()
        if state_payload is None or not code or not hmac.compare_digest(state_param, state_payload.nonce):
            resp = web.Response(status=400, text="Invalid or expired OAuth2 state", content_type="text/plain")
            resp.del_cookie(OAUTH_STATE_COOKIE_NAME, path="/")
            return resp

        redirect_uri = settings.resolve_redirect_uri()
        try:
            identity = await self._code_exchanger(settings.client_id, settings.client_secret, redirect_uri, code)
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("Discord OAuth2 code exchange failed: %s", exc)
            raise web.HTTPBadGateway(text="Failed to complete Discord authentication") from exc

        session_cookie_val, _ = encode_session_cookie(
            identity,
            secret=settings.session_secret,
            ttl_seconds=settings.session_ttl_seconds,
        )
        resp = web.Response(status=302, headers={"Location": state_payload.next_path, "Cache-Control": "no-store"})
        resp.del_cookie(OAUTH_STATE_COOKIE_NAME, path="/")
        resp.set_cookie(
            SESSION_COOKIE_NAME,
            session_cookie_val,
            httponly=True,
            samesite="Lax",
            secure=is_secure_request(request, public_base_url=settings.public_base_url),
            max_age=settings.session_ttl_seconds,
            path="/",
        )
        return resp

    async def _handle_auth_logout(self, request: web.Request) -> web.Response:
        settings = self._get_oauth_settings()
        public_base_url = settings.public_base_url if settings is not None else ""
        if not verify_same_origin(request, public_base_url=public_base_url):
            return web.json_response({"ok": False, "error": "Invalid request origin."}, status=403)

        user = self._read_session_user(request)
        if user is not None:
            csrf = request.headers.get("X-CSRF-Token", "").strip()
            if not csrf or not hmac.compare_digest(csrf, user.csrf_token):
                return web.json_response({"ok": False, "error": "Invalid CSRF token."}, status=403)

        resp = web.json_response({"ok": True}, headers={"Cache-Control": "no-store"})
        resp.del_cookie(SESSION_COOKIE_NAME, path="/")
        return resp

    async def _serve_auth_status(self, request: web.Request, guild_id: int) -> web.Response:
        settings = self._get_oauth_settings()
        oauth_configured = bool(settings is not None and settings.configured)
        user = self._read_session_user(request)
        if self._permission_checker is not None:
            perm = await self._permission_checker(guild_id, user)
        else:
            perm = ControlPermissionResult(
                allowed=False,
                control_mode="off",
                dj_role_id=None,
                dj_role_name=None,
                reason="Web controller is disabled for this server.",
            )

        payload: dict[str, Any] = {
            "oauth_configured": oauth_configured,
            "authenticated": user is not None,
            "user": user.to_public_dict() if user is not None else None,
            "control_mode": perm.control_mode,
            "dj_role_name": perm.dj_role_name,
            "can_control": perm.allowed if oauth_configured else False,
            "reason": perm.reason if oauth_configured else "Discord OAuth2 is not configured on this bot.",
            "csrf_token": user.csrf_token if user is not None else None,
        }
        return web.json_response(payload, headers={"Cache-Control": "no-store"})

    async def _authorize_control_request(
        self, request: web.Request, guild_id: int
    ) -> tuple[SessionUser, dict[str, Any], ControlHandler]:
        settings = self._get_oauth_settings()
        if settings is None or not settings.configured:
            raise ControlActionError(503, "Discord OAuth2 is not configured.")

        if not verify_same_origin(request, public_base_url=settings.public_base_url):
            raise ControlActionError(403, "Invalid request origin.")

        user = self._read_session_user(request)
        if user is None:
            raise ControlActionError(401, "Discord sign-in required.")

        csrf = request.headers.get("X-CSRF-Token", "").strip()
        if not csrf or not hmac.compare_digest(csrf, user.csrf_token):
            raise ControlActionError(403, "Invalid CSRF token.")

        control_handler = self._control_handler
        if self._permission_checker is None or control_handler is None:
            raise ControlActionError(503, "Web controller is unavailable.")

        perm = await self._permission_checker(guild_id, user)
        if not perm.allowed:
            raise ControlActionError(403, perm.reason)

        remaining = self._cooldown_limiter.check_and_consume(guild_id, user.user_id, settings.action_cooldown_seconds)
        if remaining is not None:
            raise web.HTTPTooManyRequests(
                text=json.dumps({"ok": False, "error": f"Please wait {remaining:.1f}s between controller actions."}),
                content_type="application/json",
                headers={"Retry-After": f"{remaining:.2f}", "Cache-Control": "no-store"},
            )

        try:
            raw_body: object = await request.json()
        except (json.JSONDecodeError, ValueError) as exc:
            raise ControlActionError(400, "Request body must be valid JSON.") from exc
        if not isinstance(raw_body, dict):
            raise ControlActionError(400, "Request body must be a JSON object.")

        return user, cast("dict[str, Any]", raw_body), control_handler

    async def _serve_control(self, request: web.Request, guild_id: int) -> web.Response:
        try:
            user, body, control_handler = await self._authorize_control_request(request, guild_id)
            result = await control_handler(guild_id, user, body)
        except ControlActionError as exc:
            return web.json_response(
                {"ok": False, "error": exc.message},
                status=exc.status,
                headers={"Cache-Control": "no-store"},
            )
        return web.json_response(result, headers={"Cache-Control": "no-store"})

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

    async def _handle_auth(self, request: web.Request) -> web.Response:
        guild_id = await self._authorize(request)
        return await self._serve_auth_status(request, guild_id)

    async def _handle_control(self, request: web.Request) -> web.Response:
        guild_id = await self._authorize(request)
        return await self._serve_control(request, guild_id)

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

    async def _handle_public_auth(self, request: web.Request) -> web.Response:
        guild_id = await self._authorize_public_guild(request)
        return await self._serve_auth_status(request, guild_id)

    async def _handle_public_control(self, request: web.Request) -> web.Response:
        guild_id = await self._authorize_public_guild(request)
        return await self._serve_control(request, guild_id)

    async def _handle_live_index(self, request: web.Request) -> web.Response:
        guild_id = await self._authorize_live_station()
        return self._render_player_page(
            guild_id,
            auth_mode="public",
            route_prefix="/live",
            guild_name_override=LIVE_STATION_DISPLAY_NAME,
        )

    async def _handle_live_now_playing(self, request: web.Request) -> web.Response:
        guild_id = await self._authorize_live_station()
        return self._serve_now_playing(guild_id, guild_name_override=LIVE_STATION_DISPLAY_NAME)

    async def _handle_live_events(self, request: web.Request) -> web.StreamResponse:
        guild_id = await self._authorize_live_station()
        return await self._serve_events(request, guild_id, guild_name_override=LIVE_STATION_DISPLAY_NAME)

    async def _handle_live_stream(self, request: web.Request) -> web.StreamResponse:
        guild_id = await self._authorize_live_station()
        return await self._serve_stream(request, guild_id)

    async def _handle_live_auth(self, request: web.Request) -> web.Response:
        guild_id = await self._authorize_live_station()
        return await self._serve_auth_status(request, guild_id)

    async def _handle_live_control(self, request: web.Request) -> web.Response:
        guild_id = await self._authorize_live_station()
        return await self._serve_control(request, guild_id)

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
