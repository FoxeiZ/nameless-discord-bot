from __future__ import annotations

import asyncio
import struct

import pytest
from aiohttp.test_utils import TestClient, TestServer
from nameless.command.webradio.events import RadioTrackInfo
from nameless.command.webradio.hub import (
    MAX_LISTENER_QUEUE_PAGES,
    GuildStreamHub,
    ListenerLimitError,
    WebRadioHubRegistry,
)
from nameless.command.webradio.ogg import OPUS_SILENCE_FRAME
from nameless.command.webradio.ws_receiver import FRAME_HEADER_STRUCT, MSG_OPUS, MSG_RESET, WebRadioWsReceiver


@pytest.mark.asyncio
async def test_guild_hub_paces_live_packets_silence_and_reset() -> None:
    registry = WebRadioHubRegistry(max_listeners_per_guild=2)
    try:
        hub = registry.get_hub(42)
        sub, headers = hub.add_listener()
        assert headers[:4] == b"OggS"
        assert hub.listener_count == 1

        # live opus packet goes out cleanly before silence fallback
        hub.push_opus(b"\xaa\xbb\xcc")
        hub.step_once()
        page_1 = sub.queue.get_nowait()
        assert page_1 is not None
        assert page_1[:4] == b"OggS"
        assert b"\xaa\xbb\xcc" in page_1

        # empty buffer falls back to silence keepalive frame when listeners exist
        hub.step_once()
        page_2 = sub.queue.get_nowait()
        assert page_2 is not None
        assert OPUS_SILENCE_FRAME in page_2

        # reset clears queued audio packets cleanly
        hub.push_opus(b"\x11\x22")
        hub.push_opus(b"\x33\x44")
        hub.reset_audio()
        hub.step_once()
        page_3 = sub.queue.get_nowait()
        assert page_3 is not None
        assert OPUS_SILENCE_FRAME in page_3

        # slow listener queue stays bounded without blocking
        for _ in range(MAX_LISTENER_QUEUE_PAGES + 10):
            hub.step_once()
        assert sub.queue.qsize() == MAX_LISTENER_QUEUE_PAGES
    finally:
        await registry.close_all()


@pytest.mark.asyncio
async def test_guild_hub_enforces_listener_limit_and_sse_events() -> None:
    registry = WebRadioHubRegistry(max_listeners_per_guild=1)
    try:
        hub = registry.get_hub(99)
        sub, _ = hub.add_listener()

        with pytest.raises(ListenerLimitError):
            hub.add_listener()

        sse_queue = hub.broadcaster.subscribe()
        hub.state.now_playing = RadioTrackInfo(
            title="Track Alpha",
            author="Artist One",
            identifier="id-1",
            length_ms=120_000,
        )
        hub.update_state(event_name="nowplaying")
        event = sse_queue.get_nowait()
        assert event is not None
        event_name, payload = event
        assert event_name == "nowplaying"
        assert payload["now_playing"]["title"] == "Track Alpha"

        hub.broadcaster.unsubscribe(sse_queue)
        hub.remove_listener(sub.listener_id)
        assert hub.listener_count == 0
    finally:
        await registry.close_all()


@pytest.mark.asyncio
async def test_ws_receiver_authenticates_and_dispatches_frames() -> None:
    registry = WebRadioHubRegistry()
    receiver = WebRadioWsReceiver(registry, ws_secret="top-secret-ws")

    try:
        async with TestClient(TestServer(receiver.app)) as client:
            # unauthorized without secret
            resp = await client.get("/lavaradio")
            assert resp.status == 401

            # wrong secret
            resp_bad = await client.get("/lavaradio", headers={"X-LavaRadio-Secret": "wrong"})
            assert resp_bad.status == 401

            hub = registry.get_hub(1457268148368838668)
            sub, _ = hub.add_listener()

            async with client.ws_connect("/lavaradio", headers={"X-LavaRadio-Secret": "top-secret-ws"}) as ws:
                opus_frame = FRAME_HEADER_STRUCT.pack(1457268148368838668, MSG_OPUS) + b"\xde\xad\xbe\xef"
                await ws.send_bytes(opus_frame)

                received_payload = False
                deadline = asyncio.get_running_loop().time() + 1.0
                while asyncio.get_running_loop().time() < deadline:
                    page = await asyncio.wait_for(sub.queue.get(), timeout=1.0)
                    assert page is not None
                    if b"\xde\xad\xbe\xef" in page:
                        received_payload = True
                        break
                assert received_payload

                # push another packet then reset via websocket control frame
                await ws.send_bytes(FRAME_HEADER_STRUCT.pack(1457268148368838668, MSG_OPUS) + b"\xca\xfe")
                await ws.send_bytes(FRAME_HEADER_STRUCT.pack(1457268148368838668, MSG_RESET))
                await asyncio.sleep(0.05)

                # drain queued pages and assert no stale 0xcafe packet remains after reset
                while not sub.queue.empty():
                    sub.queue.get_nowait()
                await asyncio.sleep(0.05)
                next_page = await asyncio.wait_for(sub.queue.get(), timeout=1.0)
                assert next_page is not None
                assert b"\xca\xfe" not in next_page
                assert struct.unpack_from("<4s", next_page, 0)[0] == b"OggS"
    finally:
        await registry.close_all()


@pytest.mark.asyncio
async def test_guild_stream_hub_zero_cpu_pacer_starts_and_stops_with_listeners() -> None:
    transitions: list[tuple[int, int, int]] = []

    async def on_change(guild_id: int, previous: int, current: int) -> None:
        transitions.append((guild_id, previous, current))

    hub = GuildStreamHub(4201, max_listeners=4, on_listener_change=on_change)
    try:
        # pushing opus with zero listeners must neither start pacer nor buffer audio
        hub.push_opus(b"\x01\x02\x03")
        assert hub.listener_count == 0
        assert hub.is_pacer_running is False

        sub1, _ = hub.add_listener()
        await asyncio.sleep(0)
        assert hub.listener_count == 1
        assert hub.is_pacer_running is True
        assert transitions == [(4201, 0, 1)]

        sub2, _ = hub.add_listener()
        await asyncio.sleep(0)
        assert hub.listener_count == 2
        assert transitions == [(4201, 0, 1)]

        # removing first listener keeps pacer active without emitting 1 -> 0
        hub.remove_listener(sub1.listener_id)
        await asyncio.sleep(0)
        assert hub.listener_count == 1
        assert hub.is_pacer_running is True
        assert transitions == [(4201, 0, 1)]

        # removing final listener stops pacer task and emits 1 -> 0
        hub.remove_listener(sub2.listener_id)
        await asyncio.sleep(0.05)
        assert hub.listener_count == 0
        assert hub.is_pacer_running is False
        assert transitions == [(4201, 0, 1), (4201, 1, 0)]
    finally:
        await hub.close()
