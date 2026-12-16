from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import delete, desc, func
from sqlmodel import col, select

from nameless.command.music.player.sponsorblock import (
    DEFAULT_SPONSORBLOCK_MODE,
    VALID_SPONSORBLOCK_MODES,
    serialize_sponsorblock_categories,
)
from nameless.db.models.music import MusicPlayEvent, PersistedPlayerSnapshot, PlayerSettings
from nameless.db.repositories.base import BaseRepository
from nameless.db.repositories.guild import GuildRepository

if TYPE_CHECKING:
    from collections.abc import Iterable

    from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True, slots=True)
class TrackPlayStat:
    title: str
    author: str
    play_count: int


@dataclass(frozen=True, slots=True)
class ArtistPlayStat:
    author: str
    play_count: int


@dataclass(frozen=True, slots=True)
class MusicListeningStats:
    total_plays: int
    unique_tracks: int
    total_duration_ms: int
    sponsorblock_saved_ms: int
    top_tracks: tuple[TrackPlayStat, ...]
    top_artists: tuple[ArtistPlayStat, ...]


YOUTUBE_SOURCE_NAMES: tuple[str, ...] = ("youtube", "youtubemusic")


def _empty_artist_scores() -> dict[str, int]:
    return {}


@dataclass(frozen=True, slots=True)
class GuildAutoplayContext:
    recent_identifiers: tuple[str, ...] = ()
    recent_authors: tuple[str, ...] = ()
    human_seeds: tuple[str, ...] = ()
    artist_scores: dict[str, int] = field(default_factory=_empty_artist_scores)


class PlayerSettingsRepository(BaseRepository[PlayerSettings]):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, PlayerSettings)

    @staticmethod
    def _validate_volume(volume: int) -> None:
        if not 0 <= volume <= 500:
            raise ValueError(f"default_volume must be between 0 and 500, got {volume}")

    @staticmethod
    def _validate_sponsorblock_mode(mode: str) -> str:
        normalized = mode.strip().lower()
        if normalized not in VALID_SPONSORBLOCK_MODES:
            valid = ", ".join(VALID_SPONSORBLOCK_MODES)
            raise ValueError(f"sponsorblock_mode must be one of {valid}, got {mode!r}")
        return normalized

    async def get_by_guild_id(self, guild_id: int) -> PlayerSettings | None:
        stmt = select(PlayerSettings).where(PlayerSettings.GuildId == guild_id)
        result = await self.session.execute(stmt)
        return result.scalars().first()

    async def get_or_create_settings(
        self,
        guild_id: int,
        *,
        default_volume: int = 100,
        default_eq_preset: str | None = None,
        auto_pause: bool = True,
        auto_disconnect: bool = True,
        autoplay: bool = True,
        sponsorblock_mode: str = DEFAULT_SPONSORBLOCK_MODE,
        sponsorblock_categories: str | None = None,
    ) -> PlayerSettings:
        settings = await self.get_by_guild_id(guild_id)
        if settings is not None:
            return settings

        self._validate_volume(default_volume)
        validated_mode = self._validate_sponsorblock_mode(sponsorblock_mode)
        await GuildRepository(self.session).get_or_create(guild_id)
        settings = PlayerSettings(
            GuildId=guild_id,
            default_volume=default_volume,
            default_eq_preset=default_eq_preset,
            auto_pause=auto_pause,
            auto_disconnect=auto_disconnect,
            autoplay=autoplay,
            sponsorblock_mode=validated_mode,
            sponsorblock_categories=sponsorblock_categories,
        )
        return await self.create(settings)

    async def _commit_and_refresh(self, settings: PlayerSettings) -> PlayerSettings:
        self.session.add(settings)
        await self.session.commit()
        await self.session.refresh(settings)
        return settings

    async def set_default_volume(self, guild_id: int, volume: int) -> PlayerSettings:
        self._validate_volume(volume)
        settings = await self.get_or_create_settings(guild_id)
        settings.default_volume = volume
        return await self._commit_and_refresh(settings)

    async def set_default_eq_preset(self, guild_id: int, preset: str | None) -> PlayerSettings:
        settings = await self.get_or_create_settings(guild_id)
        settings.default_eq_preset = preset
        return await self._commit_and_refresh(settings)

    async def set_auto_pause(self, guild_id: int, enabled: bool) -> PlayerSettings:
        settings = await self.get_or_create_settings(guild_id)
        settings.auto_pause = enabled
        return await self._commit_and_refresh(settings)

    async def set_auto_disconnect(self, guild_id: int, enabled: bool) -> PlayerSettings:
        settings = await self.get_or_create_settings(guild_id)
        settings.auto_disconnect = enabled
        return await self._commit_and_refresh(settings)

    async def set_autoplay(self, guild_id: int, enabled: bool) -> PlayerSettings:
        settings = await self.get_or_create_settings(guild_id)
        settings.autoplay = enabled
        return await self._commit_and_refresh(settings)

    async def set_sponsorblock(
        self,
        guild_id: int,
        mode: str,
        categories: Iterable[str] | None = None,
    ) -> PlayerSettings:
        validated_mode = self._validate_sponsorblock_mode(mode)
        settings = await self.get_or_create_settings(guild_id)
        settings.sponsorblock_mode = validated_mode
        if categories is not None:
            serialized = serialize_sponsorblock_categories(categories)
            settings.sponsorblock_categories = serialized or None
        return await self._commit_and_refresh(settings)

    async def get_youtube_visitor_data(self, guild_id: int) -> str | None:
        settings = await self.get_by_guild_id(guild_id)
        if settings is None or not settings.youtube_visitor_data:
            return None
        normalized = settings.youtube_visitor_data.strip()
        return normalized or None

    async def set_youtube_visitor_data(self, guild_id: int, visitor_data: str | None) -> PlayerSettings:
        settings = await self.get_or_create_settings(guild_id)
        normalized = visitor_data.strip() if visitor_data else None
        settings.youtube_visitor_data = normalized or None
        return await self._commit_and_refresh(settings)

    async def get_or_set_youtube_visitor_data(self, guild_id: int, visitor_data: str | None = None) -> str | None:
        existing = await self.get_youtube_visitor_data(guild_id)
        if existing is not None or not visitor_data:
            return existing
        updated = await self.set_youtube_visitor_data(guild_id, visitor_data)
        return updated.youtube_visitor_data

    async def delete_by_guild_id(self, guild_id: int) -> bool:
        settings = await self.get_by_guild_id(guild_id)
        if settings is None or settings.Id is None:
            return False
        return await self.delete(settings.Id)


class MusicStatsRepository(BaseRepository[MusicPlayEvent]):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, MusicPlayEvent)

    async def record_play_event(
        self,
        *,
        guild_id: int,
        user_id: int | None,
        track_title: str,
        track_author: str,
        track_identifier: str,
        source_name: str = "unknown",
        duration_ms: int = 0,
        sponsorblock_saved_ms: int = 0,
    ) -> MusicPlayEvent:
        event = MusicPlayEvent(
            guild_id=guild_id,
            user_id=user_id,
            track_title=track_title or "Unknown",
            track_author=track_author or "Unknown",
            track_identifier=track_identifier or "",
            source_name=source_name or "unknown",
            duration_ms=max(0, duration_ms),
            sponsorblock_saved_ms=max(0, sponsorblock_saved_ms),
        )
        return await self.create(event)

    async def add_sponsorblock_saved(self, event_id: int, duration_ms: int) -> None:
        if duration_ms <= 0:
            return
        event = await self.get_by_id(event_id)
        if event is None:
            return
        event.sponsorblock_saved_ms += duration_ms
        self.session.add(event)
        await self.session.commit()

    async def _collect_stats(
        self,
        *,
        guild_id: int,
        user_id: int | None = None,
        top_limit: int = 5,
    ) -> MusicListeningStats:
        filters = [MusicPlayEvent.guild_id == guild_id]
        if user_id is not None:
            filters.append(MusicPlayEvent.user_id == user_id)

        totals_stmt = select(
            func.count(MusicPlayEvent.Id),  # type: ignore[arg-type]
            func.count(func.distinct(MusicPlayEvent.track_identifier)),
            func.coalesce(func.sum(MusicPlayEvent.duration_ms), 0),
            func.coalesce(func.sum(MusicPlayEvent.sponsorblock_saved_ms), 0),
        ).where(*filters)
        totals_row = (await self.session.execute(totals_stmt)).one()
        total_plays = int(totals_row[0] or 0)
        unique_tracks = int(totals_row[1] or 0)
        total_duration_ms = int(totals_row[2] or 0)
        sponsorblock_saved_ms = int(totals_row[3] or 0)

        if total_plays == 0:
            return MusicListeningStats(
                total_plays=0,
                unique_tracks=0,
                total_duration_ms=0,
                sponsorblock_saved_ms=0,
                top_tracks=(),
                top_artists=(),
            )

        play_count_expr = func.count(MusicPlayEvent.Id)  # type: ignore[arg-type]
        top_tracks_stmt = (
            select(
                MusicPlayEvent.track_title,
                MusicPlayEvent.track_author,
                play_count_expr.label("play_count"),
            )
            .where(*filters)
            .group_by(MusicPlayEvent.track_identifier, MusicPlayEvent.track_title, MusicPlayEvent.track_author)
            .order_by(desc(play_count_expr), MusicPlayEvent.track_title)
            .limit(top_limit)
        )
        top_tracks_rows = (await self.session.execute(top_tracks_stmt)).all()
        top_tracks = tuple(
            TrackPlayStat(title=str(row[0]), author=str(row[1]), play_count=int(row[2])) for row in top_tracks_rows
        )

        top_artists_stmt = (
            select(
                MusicPlayEvent.track_author,
                play_count_expr.label("play_count"),
            )
            .where(*filters)
            .group_by(MusicPlayEvent.track_author)
            .order_by(desc(play_count_expr), MusicPlayEvent.track_author)
            .limit(top_limit)
        )
        top_artists_rows = (await self.session.execute(top_artists_stmt)).all()
        top_artists = tuple(ArtistPlayStat(author=str(row[0]), play_count=int(row[1])) for row in top_artists_rows)

        return MusicListeningStats(
            total_plays=total_plays,
            unique_tracks=unique_tracks,
            total_duration_ms=total_duration_ms,
            sponsorblock_saved_ms=sponsorblock_saved_ms,
            top_tracks=top_tracks,
            top_artists=top_artists,
        )

    async def get_guild_stats(self, guild_id: int, *, top_limit: int = 5) -> MusicListeningStats:
        return await self._collect_stats(guild_id=guild_id, top_limit=top_limit)

    async def get_user_stats(self, guild_id: int, user_id: int, *, top_limit: int = 5) -> MusicListeningStats:
        return await self._collect_stats(guild_id=guild_id, user_id=user_id, top_limit=top_limit)

    async def get_autoplay_context(
        self,
        guild_id: int,
        *,
        recent_limit: int = 40,
        seed_limit: int = 10,
        artist_limit: int = 15,
    ) -> GuildAutoplayContext:
        recent_stmt = (
            select(MusicPlayEvent.track_identifier, MusicPlayEvent.track_author)
            .where(MusicPlayEvent.guild_id == guild_id)
            .order_by(desc(col(MusicPlayEvent.played_at)), desc(col(MusicPlayEvent.Id)))
            .limit(max(0, recent_limit))
        )
        recent_rows = (await self.session.execute(recent_stmt)).all()

        recent_identifiers_seen: dict[str, None] = {}
        recent_authors: list[str] = []
        for raw_id, raw_author in recent_rows:
            identifier = str(raw_id or "").strip()
            if identifier and identifier not in recent_identifiers_seen:
                recent_identifiers_seen[identifier] = None
            author = str(raw_author or "").strip().lower()
            if author and author != "unknown" and len(recent_authors) < 3:
                recent_authors.append(author)

        human_play_count = func.count(col(MusicPlayEvent.Id))
        human_last_played = func.max(col(MusicPlayEvent.played_at))
        seed_stmt = (
            select(MusicPlayEvent.track_identifier)
            .where(
                MusicPlayEvent.guild_id == guild_id,
                col(MusicPlayEvent.user_id).is_not(None),
                MusicPlayEvent.track_identifier != "",
                func.lower(MusicPlayEvent.source_name).in_(YOUTUBE_SOURCE_NAMES),
            )
            .group_by(MusicPlayEvent.track_identifier)
            .order_by(desc(human_last_played), desc(human_play_count))
            .limit(max(0, seed_limit))
        )
        seed_rows = (await self.session.execute(seed_stmt)).all()
        human_seeds = tuple(str(row[0]).strip() for row in seed_rows if row[0] and str(row[0]).strip())

        normalized_author = func.lower(func.trim(MusicPlayEvent.track_author))
        artist_count_expr = func.count(col(MusicPlayEvent.Id))
        artist_stmt = (
            select(
                normalized_author.label("author_key"),
                artist_count_expr.label("play_count"),
            )
            .where(
                MusicPlayEvent.guild_id == guild_id,
                normalized_author != "",
                normalized_author != "unknown",
            )
            .group_by(normalized_author)
            .order_by(desc(artist_count_expr), normalized_author)
            .limit(max(0, artist_limit))
        )
        artist_rows = (await self.session.execute(artist_stmt)).all()
        artist_scores = {str(row[0]): int(row[1]) for row in artist_rows if row[0]}

        return GuildAutoplayContext(
            recent_identifiers=tuple(recent_identifiers_seen.keys()),
            recent_authors=tuple(recent_authors),
            human_seeds=human_seeds,
            artist_scores=artist_scores,
        )


def _normalize_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class PlayerSnapshotRepository(BaseRepository[PersistedPlayerSnapshot]):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, PersistedPlayerSnapshot)

    async def get_by_guild_id(self, guild_id: int) -> PersistedPlayerSnapshot | None:
        stmt = select(PersistedPlayerSnapshot).where(PersistedPlayerSnapshot.guild_id == guild_id)
        result = await self.session.execute(stmt)
        return result.scalars().first()

    async def upsert_snapshot(
        self,
        *,
        guild_id: int,
        channel_id: int,
        trigger_channel_id: int | None,
        payload_json: str,
        updated_at: datetime | None = None,
    ) -> PersistedPlayerSnapshot:
        timestamp = _normalize_utc(updated_at or datetime.now(UTC))
        existing = await self.get_by_guild_id(guild_id)
        if existing is not None:
            existing.channel_id = channel_id
            existing.trigger_channel_id = trigger_channel_id
            existing.payload_json = payload_json
            existing.updated_at = timestamp
            self.session.add(existing)
            await self.session.commit()
            await self.session.refresh(existing)
            return existing

        snapshot = PersistedPlayerSnapshot(
            guild_id=guild_id,
            channel_id=channel_id,
            trigger_channel_id=trigger_channel_id,
            payload_json=payload_json,
            updated_at=timestamp,
        )
        return await self.create(snapshot)

    async def list_recent(
        self,
        *,
        max_age_seconds: int | None = None,
        now: datetime | None = None,
    ) -> list[PersistedPlayerSnapshot]:
        stmt = select(PersistedPlayerSnapshot).order_by(desc(PersistedPlayerSnapshot.updated_at))  # type: ignore[arg-type]
        result = await self.session.execute(stmt)
        rows = list(result.scalars().all())
        if max_age_seconds is None:
            return rows
        if max_age_seconds <= 0:
            return []

        cutoff = _normalize_utc(now or datetime.now(UTC)) - timedelta(seconds=max_age_seconds)
        return [row for row in rows if _normalize_utc(row.updated_at) >= cutoff]

    async def delete_by_guild_id(self, guild_id: int) -> bool:
        stmt = delete(PersistedPlayerSnapshot).where(PersistedPlayerSnapshot.guild_id == guild_id)  # type: ignore[arg-type]
        result = await self.session.execute(stmt)
        await self.session.commit()
        return int(getattr(result, "rowcount", 0) or 0) > 0

    async def delete_stale(self, *, max_age_seconds: int, now: datetime | None = None) -> int:
        rows = await self.list_recent()
        cutoff = _normalize_utc(now or datetime.now(UTC)) - timedelta(seconds=max(0, max_age_seconds))
        stale_ids = [row.Id for row in rows if row.Id is not None and _normalize_utc(row.updated_at) < cutoff]
        if not stale_ids:
            return 0
        stmt = delete(PersistedPlayerSnapshot).where(PersistedPlayerSnapshot.Id.in_(stale_ids))  # type: ignore[union-attr]
        result = await self.session.execute(stmt)
        await self.session.commit()
        return int(getattr(result, "rowcount", 0) or 0)
