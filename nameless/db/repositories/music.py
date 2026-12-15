"""Music player repository."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import delete, desc, func
from sqlmodel import select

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
    """Aggregated play count for a single track."""

    title: str
    author: str
    play_count: int


@dataclass(frozen=True, slots=True)
class ArtistPlayStat:
    """Aggregated play count for a single artist."""

    author: str
    play_count: int


@dataclass(frozen=True, slots=True)
class MusicListeningStats:
    """Aggregated listening metrics for a guild or user scope."""

    total_plays: int
    unique_tracks: int
    total_duration_ms: int
    sponsorblock_saved_ms: int
    top_tracks: tuple[TrackPlayStat, ...]
    top_artists: tuple[ArtistPlayStat, ...]


class PlayerSettingsRepository(BaseRepository[PlayerSettings]):
    """Guild-level persistence for music player settings."""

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
        """Return persisted settings for a guild, if present."""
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
        """Return settings for a guild, creating default settings if absent."""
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
        """Persist the guild's default playback volume."""
        self._validate_volume(volume)
        settings = await self.get_or_create_settings(guild_id)
        settings.default_volume = volume
        return await self._commit_and_refresh(settings)

    async def set_default_eq_preset(self, guild_id: int, preset: str | None) -> PlayerSettings:
        """Persist the guild's default equalizer/filter preset name."""
        settings = await self.get_or_create_settings(guild_id)
        settings.default_eq_preset = preset
        return await self._commit_and_refresh(settings)

    async def set_auto_pause(self, guild_id: int, enabled: bool) -> PlayerSettings:
        """Persist whether the player auto-pauses when the voice channel empties."""
        settings = await self.get_or_create_settings(guild_id)
        settings.auto_pause = enabled
        return await self._commit_and_refresh(settings)

    async def set_auto_disconnect(self, guild_id: int, enabled: bool) -> PlayerSettings:
        """Persist whether the player auto-disconnects when empty or inactive."""
        settings = await self.get_or_create_settings(guild_id)
        settings.auto_disconnect = enabled
        return await self._commit_and_refresh(settings)

    async def set_autoplay(self, guild_id: int, enabled: bool) -> PlayerSettings:
        """Persist whether autoplay is enabled by default for the guild."""
        settings = await self.get_or_create_settings(guild_id)
        settings.autoplay = enabled
        return await self._commit_and_refresh(settings)

    async def set_sponsorblock(
        self,
        guild_id: int,
        mode: str,
        categories: Iterable[str] | None = None,
    ) -> PlayerSettings:
        """Persist the guild's SponsorBlock mode and optional custom categories."""
        validated_mode = self._validate_sponsorblock_mode(mode)
        settings = await self.get_or_create_settings(guild_id)
        settings.sponsorblock_mode = validated_mode
        if categories is not None:
            serialized = serialize_sponsorblock_categories(categories)
            settings.sponsorblock_categories = serialized or None
        return await self._commit_and_refresh(settings)

    async def delete_by_guild_id(self, guild_id: int) -> bool:
        """Delete persisted settings for a guild. Returns whether a row existed."""
        settings = await self.get_by_guild_id(guild_id)
        if settings is None or settings.Id is None:
            return False
        return await self.delete(settings.Id)


class MusicStatsRepository(BaseRepository[MusicPlayEvent]):
    """Recording and aggregation queries for music listening statistics."""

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
        """Persist a single track playback event."""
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
        """Increment SponsorBlock time saved for a recorded play event."""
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
        """Return aggregated listening stats across an entire guild."""
        return await self._collect_stats(guild_id=guild_id, top_limit=top_limit)

    async def get_user_stats(self, guild_id: int, user_id: int, *, top_limit: int = 5) -> MusicListeningStats:
        """Return aggregated listening stats for a specific user inside a guild."""
        return await self._collect_stats(guild_id=guild_id, user_id=user_id, top_limit=top_limit)


def _normalize_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class PlayerSnapshotRepository(BaseRepository[PersistedPlayerSnapshot]):
    """Guild-level persistence for active music player snapshots across restarts."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, PersistedPlayerSnapshot)

    async def get_by_guild_id(self, guild_id: int) -> PersistedPlayerSnapshot | None:
        """Return the persisted snapshot row for a guild, if any."""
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
        """Insert or update the persisted playback snapshot for a guild."""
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
        """Return persisted snapshots ordered by recency, optionally filtering out expired entries."""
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
        """Delete any persisted snapshot row for a guild."""
        stmt = delete(PersistedPlayerSnapshot).where(PersistedPlayerSnapshot.guild_id == guild_id)  # type: ignore[arg-type]
        result = await self.session.execute(stmt)
        await self.session.commit()
        return int(getattr(result, "rowcount", 0) or 0) > 0

    async def delete_stale(self, *, max_age_seconds: int, now: datetime | None = None) -> int:
        """Delete persisted snapshots older than ``max_age_seconds`` and return deleted count."""
        rows = await self.list_recent()
        cutoff = _normalize_utc(now or datetime.now(UTC)) - timedelta(seconds=max(0, max_age_seconds))
        stale_ids = [row.Id for row in rows if row.Id is not None and _normalize_utc(row.updated_at) < cutoff]
        if not stale_ids:
            return 0
        stmt = delete(PersistedPlayerSnapshot).where(PersistedPlayerSnapshot.Id.in_(stale_ids))  # type: ignore[union-attr]
        result = await self.session.execute(stmt)
        await self.session.commit()
        return int(getattr(result, "rowcount", 0) or 0)
