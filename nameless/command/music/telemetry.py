"""Asynchronous Lavalink node telemetry collection helpers."""

from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    import pomice

__all__ = ["NodeTelemetrySnapshot", "collect_node_telemetry", "measure_node_latency_ms"]


@dataclass(frozen=True, slots=True)
class NodeTelemetrySnapshot:
    """Point-in-time telemetry snapshot for a single Lavalink node."""

    identifier: str
    connected: bool
    available: bool
    latency_ms: float | None
    local_players: int
    players_active: int | None
    players_total: int | None
    memory_used_bytes: int | None
    memory_allocated_bytes: int | None
    memory_reservable_bytes: int | None
    memory_free_bytes: int | None
    cpu_cores: int | None
    cpu_system_load: float | None
    cpu_lavalink_load: float | None
    uptime_ms: int | None
    frames_sent: int | None = None
    frames_nulled: int | None = None
    frames_deficit: int | None = None


async def measure_node_latency_ms(host: str, port: int, timeout: float = 2.0) -> float | None:
    """Measure TCP handshake latency to a Lavalink node without blocking the event loop."""
    start = time.perf_counter()
    writer: asyncio.StreamWriter | None = None
    try:
        _reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout)
        elapsed_ms = (time.perf_counter() - start) * 1000.0
    except (OSError, TimeoutError):
        return None
    else:
        return elapsed_ms
    finally:
        if writer is not None:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()


def _as_optional_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    return None


def _as_optional_float(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


async def collect_node_telemetry(node: pomice.Node, timeout: float = 2.0) -> NodeTelemetrySnapshot:
    """Collect stats and async connection latency for a Lavalink node."""
    # pomice.Node does not initialize _stats until the first Lavalink stats frame arrives
    stats = getattr(node, "_stats", None)
    raw_frames = getattr(node, "_frame_stats", None)
    frame_stats = cast("dict[str, object]", raw_frames) if isinstance(raw_frames, dict) else None
    latency_ms = await measure_node_latency_ms(node._host, node._port, timeout=timeout)

    return NodeTelemetrySnapshot(
        identifier=node._identifier,
        connected=bool(node.is_connected),
        available=bool(node._available),
        latency_ms=latency_ms,
        local_players=node.player_count,
        players_active=_as_optional_int(getattr(stats, "players_active", None)) if stats is not None else None,
        players_total=_as_optional_int(getattr(stats, "players_total", None)) if stats is not None else None,
        memory_used_bytes=_as_optional_int(getattr(stats, "used", None)) if stats is not None else None,
        memory_allocated_bytes=_as_optional_int(getattr(stats, "allocated", None)) if stats is not None else None,
        memory_reservable_bytes=_as_optional_int(getattr(stats, "reservable", None)) if stats is not None else None,
        memory_free_bytes=_as_optional_int(getattr(stats, "free", None)) if stats is not None else None,
        cpu_cores=_as_optional_int(getattr(stats, "cpu_cores", None)) if stats is not None else None,
        cpu_system_load=_as_optional_float(getattr(stats, "cpu_system_load", None)) if stats is not None else None,
        cpu_lavalink_load=_as_optional_float(getattr(stats, "cpu_process_load", None)) if stats is not None else None,
        uptime_ms=_as_optional_int(getattr(stats, "uptime", None)) if stats is not None else None,
        frames_sent=_as_optional_int(frame_stats.get("sent")) if frame_stats is not None else None,
        frames_nulled=_as_optional_int(frame_stats.get("nulled")) if frame_stats is not None else None,
        frames_deficit=_as_optional_int(frame_stats.get("deficit")) if frame_stats is not None else None,
    )
