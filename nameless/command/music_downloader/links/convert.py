from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from nameless.command.music_downloader.exceptions import NoConfidentMatchError, NoTracksFoundError
from nameless.command.music_downloader.metadata.matcher import TrackMatcher
from nameless.command.music_downloader.ytdlp.search import search
from nameless.config import nameless_config

if TYPE_CHECKING:
    from nameless.command.music_downloader.links.models import LinkMetadata
    from nameless.command.music_downloader.ytdlp.client import YtDlpClient
    from nameless.command.music_downloader.ytdlp.models import YtDlpTrack
    from nameless.config import NamelessMusicDownloaderConfig

__all__ = ["ConversionResult", "RankedCandidate", "convert"]

logger = logging.getLogger("MusicDownloaderLinks")


@dataclass(slots=True)
class RankedCandidate:
    """Scored YouTube candidate track."""

    track: YtDlpTrack
    score: float
    artist_score: float
    title_score: float
    duration_score: float


@dataclass(slots=True)
class ConversionResult:
    """Outcome of converting a link into a YouTube track target."""

    track: YtDlpTrack | None
    candidates: list[RankedCandidate]
    requires_choice: bool = False


async def convert(
    metadata: LinkMetadata,
    client: YtDlpClient,
    *,
    matcher: TrackMatcher | None = None,
    threshold: float | None = None,
    candidate_limit: int | None = None,
    pick_margin: float | None = None,
    config: NamelessMusicDownloaderConfig | None = None,
) -> ConversionResult:
    """Convert third-party streaming metadata into a ranked YouTube target track."""

    cfg = config if config is not None else nameless_config.music_downloader

    min_threshold = threshold if threshold is not None else cfg.link_match_threshold
    limit = candidate_limit if candidate_limit is not None else cfg.link_candidate_limit
    margin = pick_margin if pick_margin is not None else cfg.link_pick_margin
    track_matcher = matcher or TrackMatcher()

    primary_artist = metadata.artists[0] if metadata.artists else ""
    query = f"{metadata.title} {primary_artist}".strip()
    if not query:
        raise NoConfidentMatchError("Metadata has no usable title or artist to search for.")

    try:
        candidates_raw = await search(client, query, limit=limit)
    except NoTracksFoundError as exc:
        logger.debug("No YouTube candidates returned for query: %s", query)
        raise NoConfidentMatchError(f"No candidates found on YouTube for '{query}'.", candidates=[]) from exc

    expected_duration_sec = (metadata.duration_ms / 1000.0) if metadata.duration_ms is not None else None

    ranked_candidates: list[RankedCandidate] = []
    for candidate in candidates_raw:
        candidate_artist = candidate.artist or candidate.uploader or ""
        candidate_duration_sec = (candidate.duration_ms / 1000.0) if candidate.duration_ms > 0 else None

        match_res = track_matcher.evaluate_candidate(
            expected_title=metadata.title,
            expected_artist=primary_artist,
            expected_duration=expected_duration_sec,
            candidate_title=candidate.title,
            candidate_artist=candidate_artist,
            candidate_duration=candidate_duration_sec,
            extra_artist_hints=metadata.artists,
            threshold=min_threshold,
        )

        ranked_candidates.append(
            RankedCandidate(
                track=candidate,
                score=match_res.score,
                artist_score=match_res.artist_score,
                title_score=match_res.title_score,
                duration_score=match_res.duration_score,
            )
        )

    ranked_candidates.sort(key=lambda item: item.score, reverse=True)

    if not ranked_candidates:
        raise NoConfidentMatchError(f"No candidates evaluated for '{query}'.", candidates=[])

    top = ranked_candidates[0]
    if top.score < min_threshold:
        logger.info(
            "Conversion rejected for '%s': best score %.2f is below threshold %.2f",
            query,
            top.score,
            min_threshold,
        )
        raise NoConfidentMatchError(
            f"Best candidate scored {top.score:.2f}, below threshold {min_threshold:.2f}.",
            candidates=ranked_candidates,
        )

    # check if runner-up is too close to auto-select
    if len(ranked_candidates) >= 2:
        runner_up = ranked_candidates[1]
        score_diff = top.score - runner_up.score
        if score_diff < margin:
            logger.info(
                "Conversion for '%s' requires picker: top score %.2f vs runner-up %.2f (diff %.2f < margin %.2f)",
                query,
                top.score,
                runner_up.score,
                score_diff,
                margin,
            )
            return ConversionResult(
                track=None,
                candidates=ranked_candidates,
                requires_choice=True,
            )

    logger.info(
        "Converted %s link for '%s' -> video %s (score %.2f)",
        metadata.source or "unknown",
        query,
        top.track.video_id,
        top.score,
    )
    return ConversionResult(
        track=top.track,
        candidates=ranked_candidates,
        requires_choice=False,
    )
