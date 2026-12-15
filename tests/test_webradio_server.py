from __future__ import annotations

import asyncio
import hmac

import pytest
from aiohttp.test_utils import TestClient, TestServer
from nameless.command.webradio.events import RadioTrackInfo
from nameless.command.webradio.hub import WebRadioHubRegistry
from nameless.command.webradio.ogg import OPUS_SILENCE_FRAME
from nameless.command.webradio.server import WebRadioHttpServer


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
            assert "LAVARADIO //" in body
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
