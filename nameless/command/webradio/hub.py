"""Per-guild Opus packet pacing hub and bounded Ogg/Opus listener fan-out."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import secrets
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from nameless.command.webradio.events import GuildEventBroadcaster, RadioGuildState
from nameless.command.webradio.ogg import OPUS_SILENCE_FRAME, OggOpusWriter

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    ListenerChangeCallback = Callable[[int, int, int], Awaitable[None] | None]

logger = logging.getLogger("nameless.webradio.hub")

PACER_INTERVAL_SECONDS: Final[float] = 0.020
MAX_BUFFER_PACKETS: Final[int] = 350
MAX_LISTENER_QUEUE_PAGES: Final[int] = 150


class ListenerLimitError(RuntimeError):
    """Raised when a guild stream reaches its concurrent listener limit."""


@dataclass(slots=True)
class ListenerSubscription:
    """Single HTTP audio listener state."""

    listener_id: int
    writer: OggOpusWriter
    queue: asyncio.Queue[bytes | None]


class GuildStreamHub:
    """Manages audio packet pacing, listener queues, and SSE state for one guild."""

    def __init__(
        self,
        guild_id: int,
        *,
        max_listeners: int = 16,
        on_listener_change: ListenerChangeCallback | None = None,
    ) -> None:
        self.guild_id = guild_id
        self.max_listeners = max_listeners
        self.state = RadioGuildState(guild_id=guild_id)
        self.broadcaster = GuildEventBroadcaster()

        self._packets: deque[bytes] = deque(maxlen=MAX_BUFFER_PACKETS)
        self._listeners: dict[int, ListenerSubscription] = {}
        self._next_listener_id = 1
        self._pacer_task: asyncio.Task[None] | None = None
        self._closed = False
        self._on_listener_change = on_listener_change
        self._callback_tasks: set[asyncio.Task[None]] = set()

    @property
    def listener_count(self) -> int:
        return len(self._listeners)

    @property
    def is_pacer_running(self) -> bool:
        return self._pacer_task is not None and not self._pacer_task.done()

    def set_on_listener_change(self, callback: ListenerChangeCallback | None) -> None:
        self._on_listener_change = callback

    def ensure_started(self) -> None:
        if self._closed or self._pacer_task is not None or not self._listeners:
            return
        self._pacer_task = asyncio.create_task(self._run_pacer(), name=f"webradio-pacer-{self.guild_id}")

    def _stop_pacer(self) -> None:
        task = self._pacer_task
        self._pacer_task = None
        if task is not None and not task.done():
            task.cancel()
        self._packets.clear()

    def _notify_listener_change(self, previous: int, current: int) -> None:
        callback = self._on_listener_change
        if callback is None:
            return
        if not ((previous == 0 and current > 0) or (previous > 0 and current == 0)):
            return
        try:
            result = callback(self.guild_id, previous, current)
        except Exception:
            logger.error("Error in WebRadio listener change callback for guild %s", self.guild_id, exc_info=True)
            return

        if not inspect.isawaitable(result):
            return

        async def _run_callback() -> None:
            try:
                await result
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.error(
                    "Async error in WebRadio listener change callback for guild %s",
                    self.guild_id,
                    exc_info=True,
                )

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            if inspect.iscoroutine(result):
                result.close()
            return
        task = loop.create_task(_run_callback(), name=f"webradio-listener-change-{self.guild_id}")
        self._callback_tasks.add(task)
        task.add_done_callback(self._callback_tasks.discard)

    async def close(self) -> None:
        self._closed = True
        task = self._pacer_task
        self._pacer_task = None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self.disconnect_all(notify=False)
        for cb_task in list(self._callback_tasks):
            if not cb_task.done():
                cb_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await cb_task
        self._callback_tasks.clear()
        self._packets.clear()

    def disconnect_all(self, *, notify: bool = True) -> None:
        """Disconnect all active audio listeners and SSE subscribers."""
        previous = len(self._listeners)
        listeners = list(self._listeners.values())
        self._listeners.clear()
        self.state.listener_count = 0
        self._stop_pacer()
        for sub in listeners:
            while not sub.queue.empty():
                with contextlib.suppress(asyncio.QueueEmpty):
                    sub.queue.get_nowait()
            with contextlib.suppress(asyncio.QueueFull):
                sub.queue.put_nowait(None)
        self.broadcaster.close_all()
        if notify and previous > 0:
            self._notify_listener_change(previous, 0)

    def push_opus(self, opus_packet: bytes) -> None:
        if self._closed or not opus_packet or not self._listeners:
            return
        self.ensure_started()
        self._packets.append(opus_packet)

    def reset_audio(self) -> None:
        """Discard pre-decoded packets after seek, stop, or track change."""
        self._packets.clear()

    def add_listener(self) -> tuple[ListenerSubscription, bytes]:
        if len(self._listeners) >= self.max_listeners:
            raise ListenerLimitError(f"Guild {self.guild_id} listener limit ({self.max_listeners}) reached")

        previous = len(self._listeners)
        listener_id = self._next_listener_id
        self._next_listener_id += 1

        # serial=0 is valid per RFC 3533, but non-zero improves compatibility with some players
        serial = secrets.randbits(32) or 1
        writer = OggOpusWriter(serial=serial)
        headers = writer.build_headers(comments=(f"GUILD={self.guild_id}",))

        sub = ListenerSubscription(
            listener_id=listener_id,
            writer=writer,
            queue=asyncio.Queue(maxsize=MAX_LISTENER_QUEUE_PAGES),
        )
        self._listeners[listener_id] = sub
        self.state.listener_count = len(self._listeners)
        self.ensure_started()
        self.broadcaster.publish("listeners", {"listener_count": self.state.listener_count})
        if previous == 0:
            self._notify_listener_change(0, self.state.listener_count)
        return sub, headers

    def remove_listener(self, listener_id: int) -> None:
        previous = len(self._listeners)
        if self._listeners.pop(listener_id, None) is not None:
            current = len(self._listeners)
            self.state.listener_count = current
            if current == 0:
                self._stop_pacer()
            self.broadcaster.publish("listeners", {"listener_count": current})
            if previous > 0 and current == 0:
                self._notify_listener_change(previous, 0)

    def update_state(
        self,
        *,
        event_name: str = "state",
        guild_name: str | None = None,
    ) -> None:
        if guild_name is not None:
            self.state.guild_name = guild_name
        self.state.listener_count = len(self._listeners)
        self.broadcaster.publish(event_name, self.state.to_payload())

    def step_once(self) -> None:
        """Emit one 20 ms Opus packet (live or silence keepalive) to active listeners."""
        packet = self._packets.popleft() if self._packets else None
        if not self._listeners:
            return

        payload = packet if packet is not None else OPUS_SILENCE_FRAME
        for sub in list(self._listeners.values()):
            page = sub.writer.next_audio_page(payload)
            if sub.queue.full():
                # isolate slow clients by dropping their oldest queued page
                with contextlib.suppress(asyncio.QueueEmpty):
                    sub.queue.get_nowait()
            with contextlib.suppress(asyncio.QueueFull):
                sub.queue.put_nowait(page)

    async def _run_pacer(self) -> None:
        current_task = asyncio.current_task()
        loop = asyncio.get_running_loop()
        next_tick = loop.time()
        try:
            while not self._closed and self._listeners:
                self.step_once()
                next_tick += PACER_INTERVAL_SECONDS
                delay = next_tick - loop.time()
                if delay > 0:
                    await asyncio.sleep(delay)
                elif delay < -PACER_INTERVAL_SECONDS * 5:
                    # recover cleanly after event-loop stalls without burst catch-up
                    next_tick = loop.time()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.error("Unexpected error in WebRadio pacer for guild %s", self.guild_id, exc_info=True)
        finally:
            if self._pacer_task is current_task:
                self._pacer_task = None


class WebRadioHubRegistry:
    """Registry managing GuildStreamHub instances across guilds."""

    def __init__(
        self,
        *,
        max_listeners_per_guild: int = 16,
        on_listener_change: ListenerChangeCallback | None = None,
    ) -> None:
        self._max_listeners_per_guild = max_listeners_per_guild
        self._on_listener_change = on_listener_change
        self._hubs: dict[int, GuildStreamHub] = {}

    def set_on_listener_change(self, callback: ListenerChangeCallback | None) -> None:
        self._on_listener_change = callback
        for hub in self._hubs.values():
            hub.set_on_listener_change(callback)

    def get_hub(self, guild_id: int) -> GuildStreamHub:
        hub = self._hubs.get(guild_id)
        if hub is None:
            hub = GuildStreamHub(
                guild_id,
                max_listeners=self._max_listeners_per_guild,
                on_listener_change=self._on_listener_change,
            )
            self._hubs[guild_id] = hub
        return hub

    def find_hub(self, guild_id: int) -> GuildStreamHub | None:
        return self._hubs.get(guild_id)

    def push_opus(self, guild_id: int, opus_packet: bytes) -> None:
        self.get_hub(guild_id).push_opus(opus_packet)

    def reset_guild(self, guild_id: int) -> None:
        hub = self._hubs.get(guild_id)
        if hub is not None:
            hub.reset_audio()

    def disconnect_guild(self, guild_id: int) -> None:
        hub = self._hubs.get(guild_id)
        if hub is not None:
            hub.disconnect_all()

    async def close_guild(self, guild_id: int) -> None:
        hub = self._hubs.pop(guild_id, None)
        if hub is not None:
            await hub.close()

    async def close_all(self) -> None:
        hubs = list(self._hubs.values())
        self._hubs.clear()
        for hub in hubs:
            await hub.close()
