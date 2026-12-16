from __future__ import annotations

import asyncio
import hmac
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from aiohttp.test_utils import TestClient, TestServer
from conftest import invoke_command
from nameless.command.webradio.cog import WebRadioCog
from nameless.command.webradio.events import RadioTrackInfo
from nameless.command.webradio.hub import WebRadioHubRegistry
from nameless.command.webradio.ogg import OPUS_SILENCE_FRAME
from nameless.command.webradio.server import STATIC_DIR, WebRadioHttpServer
from nameless.config import NamelessConfig, NamelessWebRadio, NamelessWebRadioStation
from nameless.db import WebRadioRepository, db
from nameless.db.migrations import upgrade_to_head
from nameless.nameless import Nameless

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from pathlib import Path


@pytest.mark.asyncio
async def test_http_server_auth_health_and_metadata_endpoints() -> None:
    registry = WebRadioHubRegistry(max_listeners_per_guild=2)
    tokens = {1001: "secret-alpha", 1002: "secret-beta"}
    enabled = {1001}

    async def validate_token(guild_id: int, token: str) -> bool:
        expected = tokens.get(guild_id)
        if expected is None or guild_id not in enabled:
            return False
        return hmac.compare_digest(token, expected)

    server = WebRadioHttpServer(registry, token_validator=validate_token, sse_keepalive_seconds=0.1)
    try:
        hub = registry.get_hub(1001)
        hub.state.guild_name = "Test Guild"
        hub.state.now_playing = RadioTrackInfo(
            title="Synthwave Radio",
            author="DJ Unit",
            identifier="track-1",
            length_ms=180_000,
        )

        async with TestClient(TestServer(server.app)) as client:
            health = await client.get("/healthz")
            assert health.status == 200
            assert await health.text() == "ok"

            bad_guild = await client.get("/r/not-an-id/np?token=secret-alpha")
            assert bad_guild.status == 400

            missing_token = await client.get("/r/1001/np")
            assert missing_token.status == 401

            wrong_token = await client.get("/r/1001/np?token=wrong")
            assert wrong_token.status == 401

            disabled_guild = await client.get("/r/1002/np?token=secret-beta")
            assert disabled_guild.status == 401

            page = await client.get("/r/1001?token=secret-alpha")
            assert page.status == 200
            body = await page.text()
            assert "LavaRadio" in body
            assert "Test Guild" in body

            np_resp = await client.get("/r/1001/np", headers={"Authorization": "Bearer secret-alpha"})
            assert np_resp.status == 200
            np_json = await np_resp.json()
            assert np_json["guild_id"] == "1001"
            assert np_json["now_playing"]["title"] == "Synthwave Radio"
    finally:
        await registry.close_all()


@pytest.mark.asyncio
async def test_http_server_streams_ogg_and_sse_events() -> None:
    registry = WebRadioHubRegistry(max_listeners_per_guild=1)

    async def validate_token(guild_id: int, token: str) -> bool:
        return guild_id == 555 and hmac.compare_digest(token, "valid-tok")

    server = WebRadioHttpServer(registry, token_validator=validate_token, sse_keepalive_seconds=0.08)
    try:
        hub = registry.get_hub(555)
        hub.state.guild_name = "Stream Guild"

        async with TestClient(TestServer(server.app)) as client:
            # open SSE connection and read initial event + keepalive + published update
            async with client.get("/r/555/events?token=valid-tok") as sse_resp:
                assert sse_resp.status == 200
                assert sse_resp.headers["Content-Type"].startswith("text/event-stream")

                first_chunk = await asyncio.wait_for(sse_resp.content.readuntil(b"\n\n"), timeout=1.0)
                assert b"event: state" in first_chunk
                assert b"Stream Guild" in first_chunk

                hub.state.paused = True
                hub.update_state(event_name="state")
                second_chunk = await asyncio.wait_for(sse_resp.content.readuntil(b"\n\n"), timeout=1.0)
                assert b'"paused":true' in second_chunk

                # wait briefly for keepalive comment
                keepalive_chunk = await asyncio.wait_for(sse_resp.content.readuntil(b"\n\n"), timeout=1.0)
                assert keepalive_chunk == b": keepalive\n\n"

            # open audio stream and verify BOS Ogg/Opus headers + live page + 503 listener cap
            async with client.get("/r/555/stream?token=valid-tok") as stream_resp:
                assert stream_resp.status == 200
                assert stream_resp.headers["Content-Type"] == "audio/ogg"

                head_bytes = await asyncio.wait_for(stream_resp.content.readany(), timeout=1.0)
                assert head_bytes[:4] == b"OggS"
                assert b"OpusHead" in head_bytes
                assert b"OpusTags" in head_bytes

                over_limit = await client.get("/r/555/stream?token=valid-tok")
                assert over_limit.status == 503

                hub.push_opus(b"\x99\x88\x77")
                hub.step_once()
                audio_chunk = await asyncio.wait_for(stream_resp.content.readany(), timeout=1.0)
                assert audio_chunk[:4] == b"OggS"
                assert b"\x99\x88\x77" in audio_chunk or OPUS_SILENCE_FRAME in audio_chunk
    finally:
        await registry.close_all()


@pytest.mark.asyncio
async def test_http_server_disconnect_all_terminates_active_streams_and_sse() -> None:
    registry = WebRadioHubRegistry(max_listeners_per_guild=2)

    async def validate_token(guild_id: int, token: str) -> bool:
        return guild_id == 556 and hmac.compare_digest(token, "valid-tok")

    server = WebRadioHttpServer(registry, token_validator=validate_token, sse_keepalive_seconds=5.0)
    try:
        hub = registry.get_hub(556)
        async with (
            TestClient(TestServer(server.app)) as client,
            client.get("/r/556/events?token=valid-tok") as sse_resp,
            client.get("/r/556/stream?token=valid-tok") as stream_resp,
        ):
            assert sse_resp.status == 200
            assert stream_resp.status == 200
            await asyncio.wait_for(sse_resp.content.readuntil(b"\n\n"), timeout=1.0)
            await asyncio.wait_for(stream_resp.content.readany(), timeout=1.0)
            await asyncio.wait_for(sse_resp.content.readuntil(b"\n\n"), timeout=1.0)

            assert hub.listener_count == 1
            registry.disconnect_guild(556)
            hub.push_opus(b"\xde\xad\xbe\xef")
            hub.step_once()

            sse_eof = await asyncio.wait_for(sse_resp.content.read(), timeout=1.0)
            stream_eof = await asyncio.wait_for(stream_resp.content.read(), timeout=1.0)
            assert sse_eof == b""
            assert b"\xde\xad\xbe\xef" not in stream_eof
            assert sse_resp.content.at_eof()
            assert stream_resp.content.at_eof()
            assert hub.listener_count == 0
    finally:
        await registry.close_all()


@pytest.mark.asyncio
async def test_public_and_live_tokenless_routes_and_privacy_isolation() -> None:
    registry = WebRadioHubRegistry(max_listeners_per_guild=4)
    tokens = {2001: "tok-public", 2002: "tok-private"}
    public_guilds = {2001}
    station_guild: int | None = 2001

    async def validate_token(guild_id: int, token: str) -> bool:
        expected = tokens.get(guild_id)
        return expected is not None and hmac.compare_digest(token, expected)

    def validate_public(guild_id: int) -> bool:
        return guild_id in public_guilds

    def resolve_station() -> int | None:
        return station_guild

    server = WebRadioHttpServer(
        registry,
        token_validator=validate_token,
        public_validator=validate_public,
        station_guild_resolver=resolve_station,
        sse_keepalive_seconds=0.1,
    )
    try:
        hub = registry.get_hub(2001)
        hub.state.guild_name = "Public Station"
        hub.state.paused = True
        hub.state.now_playing = RadioTrackInfo(title="Lo-Fi Rain", author="Bot", identifier="lofi-1")

        async with TestClient(TestServer(server.app)) as client:
            live_page = await client.get("/live")
            assert live_page.status == 200
            live_html = await live_page.text()
            assert 'data-auth-mode="public"' in live_html
            assert 'data-stream-path="/live/stream"' in live_html
            assert 'data-events-path="/live/events"' in live_html
            assert 'data-np-path="/live/np"' in live_html
            assert "tok-public" not in live_html

            live_np = await client.get("/live/np")
            assert live_np.status == 200
            assert (await live_np.json())["paused"] is True

            async with client.get("/live/stream") as live_stream:
                assert live_stream.status == 200
                bos = await asyncio.wait_for(live_stream.content.readany(), timeout=1.0)
                assert bos[:4] == b"OggS"

            pub_page = await client.get("/public/2001")
            assert pub_page.status == 200
            pub_html = await pub_page.text()
            assert 'data-stream-path="/public/2001/stream"' in pub_html

            priv_token_page = await client.get("/r/2002?token=tok-private")
            assert priv_token_page.status == 200
            priv_token_html = await priv_token_page.text()
            assert 'data-auth-mode="token"' in priv_token_html
            assert 'data-stream-path="/r/2002/stream"' in priv_token_html

            # private guild must reject tokenless /public/{guild_id} access
            assert (await client.get("/public/2002")).status == 404
            assert (await client.get("/public/2002/np")).status == 404
            assert (await client.get("/public/2002/stream")).status == 404
            assert (await client.get("/public/2002/events")).status == 404

            # disabling public visibility locks /live as well
            public_guilds.discard(2001)
            assert (await client.get("/live")).status == 404
            assert (await client.get("/live/stream")).status == 404

            # served static app.js exposes Standby UI state without malformed query tokens
            app_js_resp = await client.get("/static/app.js")
            assert app_js_resp.status == 200
            app_js_text = await app_js_resp.text()
            assert "Standby" in app_js_text
            assert 'streamPath.includes("?")' in app_js_text
            assert (STATIC_DIR / "stations.js").is_file()
    finally:
        await registry.close_all()


@pytest.mark.asyncio
async def test_http_server_sse_client_cap_returns_503_and_frees_slot() -> None:
    registry = WebRadioHubRegistry(max_listeners_per_guild=4)

    async def validate_token(guild_id: int, token: str) -> bool:
        return guild_id == 3001 and hmac.compare_digest(token, "tok")

    server = WebRadioHttpServer(
        registry,
        token_validator=validate_token,
        max_sse_clients_per_guild=2,
        sse_keepalive_seconds=0.06,
    )
    try:
        async with TestClient(TestServer(server.app)) as client:
            async with (
                client.get("/r/3001/events?token=tok") as sse_one,
                client.get("/r/3001/events?token=tok") as sse_two,
            ):
                assert sse_one.status == 200
                assert sse_two.status == 200
                await asyncio.wait_for(sse_one.content.readuntil(b"\n\n"), timeout=1.0)
                await asyncio.wait_for(sse_two.content.readuntil(b"\n\n"), timeout=1.0)

                over_cap = await client.get("/r/3001/events?token=tok")
                assert over_cap.status == 503

            # allow keepalive flush to detect closed client sockets and free SSE slots
            await asyncio.sleep(0.15)
            async with client.get("/r/3001/events?token=tok") as sse_three:
                assert sse_three.status == 200
                await asyncio.wait_for(sse_three.content.readuntil(b"\n\n"), timeout=1.0)
    finally:
        await registry.close_all()


@pytest.mark.asyncio
async def test_http_server_discovery_disabled_returns_404() -> None:
    registry = WebRadioHubRegistry()

    async def validate_token(guild_id: int, token: str) -> bool:
        return guild_id == 4001 and hmac.compare_digest(token, "tok")

    server = WebRadioHttpServer(
        registry,
        token_validator=validate_token,
        discovery_enabled=False,
    )
    try:
        async with TestClient(TestServer(server.app)) as client:
            assert (await client.get("/")).status == 404
            assert (await client.get("/stations")).status == 404
            assert (await client.get("/api/stations")).status == 404

            player = await client.get("/r/4001?token=tok")
            assert player.status == 200
            player_html = await player.text()
            assert 'id="directory-link" href="/stations" hidden' in player_html
    finally:
        await registry.close_all()


@pytest.fixture(scope="module")
async def setup_webradio_server_db(tmp_path_factory: pytest.TempPathFactory) -> AsyncGenerator[None, None]:
    db_path: Path = tmp_path_factory.mktemp("webradio_server") / "webradio_server.db"
    url = f"sqlite+aiosqlite:///{db_path}"
    await db.init(url)
    await upgrade_to_head(url)
    yield
    await db.dispose()


@pytest.mark.asyncio
async def test_cog_discovery_directory_strictly_filters_privacy_and_never_leaks_tokens(
    setup_webradio_server_db: None,
) -> None:
    station = NamelessWebRadioStation(
        enabled=True,
        guild_id=9101,
        channel_id=9102,
        seed_query="https://youtube.com/playlist?list=PLdir",
        public=True,
        discoverable=True,
    )
    cfg = NamelessConfig(
        webradio=NamelessWebRadio(
            enabled=True,
            host="127.0.0.1",
            port=18080,
            ws_host="127.0.0.1",
            ws_port=18765,
            ws_secret="dir-test-secret",
            discovery_enabled=True,
            max_sse_clients_per_guild=2,
            station=station,
        )
    )
    bot = MagicMock(spec=Nameless)
    bot.config = cfg
    bot.is_shutting_down = False
    bot.is_owner = AsyncMock(return_value=False)

    guild_names = {9101: "Alpha Station", 9102: "Beta Private", 9103: "Gamma Unlisted", 9104: "Delta Public"}

    def _mock_guild(gid: int) -> discord.Guild:
        g = MagicMock(spec=discord.Guild, id=gid)
        g.name = guild_names[gid]
        return g

    def _get_guild(gid: int) -> discord.Guild | None:
        return _mock_guild(gid) if gid in guild_names else None

    bot.get_guild = MagicMock(side_effect=_get_guild)
    bot.get_cog = MagicMock(return_value=None)

    cog = WebRadioCog(bot, start_servers=False)
    await cog.cog_load()
    try:
        member = MagicMock(spec=discord.Member, id=50)
        member.guild_permissions = discord.Permissions(manage_guild=True)

        async def _run_cmd(gid: int) -> MagicMock:
            ctx = MagicMock()
            ctx.guild = _mock_guild(gid)
            ctx.author = member
            ctx.send = AsyncMock()
            return ctx

        # 9102: enabled + private
        await invoke_command(cog.enable_radio, cog, await _run_cmd(9102))
        # 9103: enabled + unlisted public
        ctx_9103 = await _run_cmd(9103)
        await invoke_command(cog.enable_radio, cog, ctx_9103)
        await invoke_command(cog.toggle_public_radio, cog, ctx_9103, enabled=True)
        # 9104: enabled + public + discoverable
        ctx_9104 = await _run_cmd(9104)
        await invoke_command(cog.enable_radio, cog, ctx_9104)
        await invoke_command(cog.toggle_public_radio, cog, ctx_9104, enabled=True)
        await invoke_command(cog.toggle_discoverable_radio, cog, ctx_9104, enabled=True)
        # 9105: disabled
        async with db.get_session_context() as session:
            await WebRadioRepository(session).set_enabled(9105, False)
            row_station = await WebRadioRepository(session).get_by_guild_id(9101)
            row_private = await WebRadioRepository(session).get_by_guild_id(9102)
            row_unlisted = await WebRadioRepository(session).get_by_guild_id(9103)
            row_public = await WebRadioRepository(session).get_by_guild_id(9104)
            assert row_station and row_private and row_unlisted and row_public
            all_tokens = [
                row_station.listen_token,
                row_private.listen_token,
                row_unlisted.listen_token,
                row_public.listen_token,
            ]

        station_hub = cog.registry.get_hub(9101)
        station_hub.state.guild_name = "Alpha Station"
        station_hub.state.paused = True
        station_hub.state.connected = True
        station_hub.state.now_playing = RadioTrackInfo(title="Sleep Track", author="Chill", identifier="slp-1")

        public_hub = cog.registry.get_hub(9104)
        public_hub.state.guild_name = "Delta Public"
        public_hub.state.paused = False
        public_hub.state.connected = True
        public_hub.state.now_playing = RadioTrackInfo(title="Live Track", author="Rock", identifier="liv-1")

        async with TestClient(TestServer(cog.http_server.app)) as client:
            home = await client.get("/")
            assert home.status == 200
            assert "Public stations" in await home.text()

            stations_page = await client.get("/stations")
            assert stations_page.status == 200
            assert "stations.js" in await stations_page.text()

            api_resp = await client.get("/api/stations")
            assert api_resp.status == 200
            raw_json = await api_resp.text()
            for secret_tok in all_tokens:
                assert secret_tok not in raw_json

            data = await api_resp.json()
            returned_ids = [item["guild_id"] for item in data["stations"]]
            assert returned_ids == ["9101", "9104"]
            assert data["stations"][0]["is_station"] is True
            assert data["stations"][0]["guild_name"] == "Radio Station"
            assert data["stations"][0]["player_url"] == "/live"
            assert data["stations"][0]["status"] == "standby"
            assert "Alpha Station" not in raw_json
            assert data["stations"][1]["guild_name"] == "Delta Public"
            assert data["stations"][1]["player_url"] == "/public/9104"
            assert data["stations"][1]["status"] == "live"

            live_page = await client.get("/live")
            assert live_page.status == 200
            live_html = await live_page.text()
            assert "Radio Station" in live_html
            assert "Alpha Station" not in live_html

            live_np = await (await client.get("/live/np")).json()
            assert live_np["guild_name"] == "Radio Station"

            # unlisted 9103 is playable at /public/9103 even though hidden from directory
            assert (await client.get("/public/9103")).status == 200
            # private 9102 is blocked at /public/9102
            assert (await client.get("/public/9102")).status == 404
    finally:
        await cog.shutdown()


@pytest.mark.asyncio
async def test_http_server_live_np_extrapolates_position_while_playing(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [100.0]
    monkeypatch.setattr("nameless.command.webradio.events.time.monotonic", lambda: clock[0])

    registry = WebRadioHubRegistry()
    hub = registry.get_hub(9201)
    hub.state.now_playing = RadioTrackInfo(title="Live Song", author="Artist", identifier="trk", length_ms=10_000)
    hub.state.connected = True
    hub.state.paused = False
    hub.state.position_ms = 2_000
    hub.state.mark_position_synced()

    async def validate_token(guild_id: int, token: str) -> bool:
        return guild_id == 9201 and hmac.compare_digest(token, "tok")

    server = WebRadioHttpServer(
        registry,
        token_validator=validate_token,
        station_guild_resolver=lambda: 9201,
        public_validator=lambda guild_id: guild_id == 9201,
    )
    try:
        async with TestClient(TestServer(server.app)) as client:
            clock[0] = 103.5
            np_playing = await (await client.get("/live/np")).json()
            assert np_playing["position_ms"] == 5_500

            # clamping prevents elapsed position from exceeding track length
            clock[0] = 120.0
            np_clamped = await (await client.get("/live/np")).json()
            assert np_clamped["position_ms"] == 10_000

            # paused state freezes reported position at the synced snapshot
            hub.state.paused = True
            hub.state.position_ms = 6_250
            hub.state.mark_position_synced()
            clock[0] = 150.0
            np_paused = await (await client.get("/live/np")).json()
            assert np_paused["position_ms"] == 6_250
    finally:
        await registry.close_all()
