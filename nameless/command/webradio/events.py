"""Per-guild WebRadio state and SSE event broadcasting."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(slots=True)
class RadioTrackInfo:
    """Serialized track metadata exposed via /np and SSE events."""

    title: str
    author: str
    identifier: str
    uri: str | None = None
    artwork_url: str | None = None
    length_ms: int = 0
    is_stream: bool = False
    source_name: str = "unknown"
    requester: str | None = None
    chapter_title: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _empty_tracks() -> list[RadioTrackInfo]:
    return []


@dataclass(slots=True)
class RadioGuildState:
    """Current read-only broadcast snapshot for one guild."""

    guild_id: int
    guild_name: str = "Discord Voice"
    now_playing: RadioTrackInfo | None = None
    queue: list[RadioTrackInfo] = field(default_factory=_empty_tracks)
    auto_queue: list[RadioTrackInfo] = field(default_factory=_empty_tracks)
    paused: bool = False
    position_ms: int = 0
    connected: bool = False
    sponsorblock_skips: int = 0
    listener_count: int = 0
    position_synced_at: float | None = field(default=None, repr=False)

    def mark_position_synced(self, synced_at: float | None = None) -> None:
        """Record the monotonic timestamp when position_ms was last synchronized."""
        self.position_synced_at = time.monotonic() if synced_at is None else synced_at

    def current_position_ms(self, now: float | None = None) -> int:
        """Compute current playback position, extrapolating while actively playing."""
        if self.now_playing is None or self.paused or not self.connected or self.position_synced_at is None:
            return self.position_ms

        current_time = time.monotonic() if now is None else now
        elapsed_ms = max(0, int((current_time - self.position_synced_at) * 1000))
        advanced = self.position_ms + elapsed_ms
        if self.now_playing.length_ms > 0 and not self.now_playing.is_stream:
            return min(advanced, self.now_playing.length_ms)
        return advanced

    def to_payload(self) -> dict[str, Any]:
        return {
            "guild_id": str(self.guild_id),
            "guild_name": self.guild_name,
            "now_playing": self.now_playing.to_dict() if self.now_playing is not None else None,
            "queue": [item.to_dict() for item in self.queue],
            "auto_queue": [item.to_dict() for item in self.auto_queue],
            "paused": self.paused,
            "position_ms": self.current_position_ms(),
            "connected": self.connected,
            "sponsorblock_skips": self.sponsorblock_skips,
            "listener_count": self.listener_count,
        }


class GuildEventBroadcaster:
    """Bounded per-guild SSE fan-out broadcaster."""

    def __init__(self, *, max_queue_size: int = 64) -> None:
        self._max_queue_size = max_queue_size
        self._subscribers: set[asyncio.Queue[tuple[str, dict[str, Any]] | None]] = set()

    @property
    def subscriber_count(self) -> int:
        """Return number of currently connected SSE subscribers."""
        return len(self._subscribers)

    def subscribe(self) -> asyncio.Queue[tuple[str, dict[str, Any]] | None]:
        queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue(maxsize=self._max_queue_size)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[tuple[str, dict[str, Any]] | None]) -> None:
        self._subscribers.discard(queue)

    def close_all(self) -> None:
        """Signal all active SSE subscribers to terminate immediately."""
        for queue in list(self._subscribers):
            while not queue.empty():
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(None)

    def publish(self, event_name: str, payload: dict[str, Any]) -> None:
        for queue in list(self._subscribers):
            if queue.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait((event_name, payload))

    @staticmethod
    def format_sse(event_name: str, payload: dict[str, Any]) -> bytes:
        serialized = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        return f"event: {event_name}\ndata: {serialized}\n\n".encode()
