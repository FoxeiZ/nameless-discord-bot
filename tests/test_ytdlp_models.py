from __future__ import annotations

from nameless.command.music_downloader.ytdlp.models import YtDlpTrack


def test_from_extraction_reads_full_payload() -> None:
    info: dict[str, object] = {
        "id": "dQw4w9WgXcQ",
        "webpage_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "title": "Never Gonna Give You Up",
        "artist": "Rick Astley",
        "uploader": "Rick Astley",
        "duration": 212.5,
        "thumbnail": "https://i.ytimg.com/vi/dQw4w9WgXcQ/maxresdefault.jpg",
        "is_live": False,
    }

    track = YtDlpTrack.from_extraction(info)

    assert track.video_id == "dQw4w9WgXcQ"
    assert track.webpage_url == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    assert track.title == "Never Gonna Give You Up"
    assert track.artist == "Rick Astley"
    assert track.uploader == "Rick Astley"
    assert track.duration_ms == 212_500
    assert track.thumbnail_url == "https://i.ytimg.com/vi/dQw4w9WgXcQ/maxresdefault.jpg"
    assert track.is_live is False


def test_from_extraction_tolerates_sparse_flat_entry() -> None:
    # recorded shape of a flat ytsearch entry: no webpage_url, thumbnail or is_live
    info: dict[str, object] = {
        "id": "abc123",
        "title": "Some Song",
        "duration": 180,
        "uploader": "Some Artist - Topic",
        "url": "https://www.youtube.com/watch?v=abc123",
        "ie_key": "Youtube",
        "webpage_url": None,
        "thumbnail": None,
        "is_live": None,
    }

    track = YtDlpTrack.from_extraction(info)

    assert track.webpage_url == "https://www.youtube.com/watch?v=abc123"
    assert track.artist == "Some Artist"
    assert track.thumbnail_url == "https://i.ytimg.com/vi/abc123/hqdefault.jpg"
    assert track.is_live is False
    assert track.duration_ms == 180_000


def test_from_extraction_falls_back_to_channel() -> None:
    info: dict[str, object] = {
        "id": "xyz",
        "title": "Song",
        "channel": "Channel Name",
        "duration": None,
    }

    track = YtDlpTrack.from_extraction(info)

    assert track.artist == "Channel Name"
    assert track.uploader == "Channel Name"
    assert track.duration_ms == 0


def test_from_extraction_uses_thumbnail_list_when_scalar_missing() -> None:
    info: dict[str, object] = {
        "id": "xyz",
        "title": "Song",
        "thumbnails": [
            {"url": "https://example.com/low.jpg"},
            {"url": "https://example.com/high.jpg"},
        ],
    }

    track = YtDlpTrack.from_extraction(info)

    assert track.thumbnail_url == "https://example.com/low.jpg"


def test_from_extraction_marks_live_status() -> None:
    info: dict[str, object] = {"id": "xyz", "title": "Live", "live_status": "is_live"}

    assert YtDlpTrack.from_extraction(info).is_live is True


def test_to_track_metadata_fills_required_fields() -> None:
    track = YtDlpTrack(
        video_id="abc123",
        webpage_url="https://www.youtube.com/watch?v=abc123",
        title="Some Song",
        artist="Some Artist",
        uploader="Some Artist - Topic",
        duration_ms=180_000,
        thumbnail_url="https://i.ytimg.com/vi/abc123/hqdefault.jpg",
        is_live=False,
    )

    metadata = track.to_track_metadata()

    assert metadata["id"] == "abc123"
    assert metadata["title"] == "Some Song"
    assert metadata["artists"] == "Some Artist"
    assert metadata["album"] == ""
    assert metadata["album_artist"] == "Some Artist"
    assert metadata["cover_url"] == "https://i.ytimg.com/vi/abc123/hqdefault.jpg"
    assert metadata["isrc"] == ""
    assert metadata["duration_ms"] == 180_000
    assert metadata.get("service") == "ytdlp"
    assert metadata.get("external_links") == {"webpage": "https://www.youtube.com/watch?v=abc123"}
