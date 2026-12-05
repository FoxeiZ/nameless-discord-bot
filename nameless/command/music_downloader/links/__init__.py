from __future__ import annotations

from nameless.command.music_downloader.links.convert import ConversionResult, RankedCandidate, convert
from nameless.command.music_downloader.links.models import LinkMetadata, LinkResolver, ResolvedLink
from nameless.command.music_downloader.links.router import get_resolver, resolve

__all__ = [
    "ConversionResult",
    "LinkMetadata",
    "LinkResolver",
    "RankedCandidate",
    "ResolvedLink",
    "convert",
    "get_resolver",
    "resolve",
]
