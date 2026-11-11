from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    import httpx

__all__ = ["LinkMetadata", "LinkResolver", "ResolvedLink"]


@dataclass(slots=True)
class LinkMetadata:
    """Normalized metadata extracted from a third-party streaming link."""

    title: str
    artists: list[str]
    album: str | None = None
    duration_ms: int | None = None
    isrc: str | None = None
    cover_url: str | None = None
    source: str = ""
    release_year: int | None = None
    track_number: int | None = None


@dataclass(slots=True)
class ResolvedLink:
    """Result of resolving a streaming link into one or more candidate tracks."""

    tracks: list[LinkMetadata]
    collection_title: str | None = None
    is_collection: bool = False


class LinkResolver(Protocol):
    """Protocol for link resolvers extracting metadata from URLs."""

    async def resolve(self, url: str, session: httpx.AsyncClient | None = None) -> ResolvedLink | None: ...
