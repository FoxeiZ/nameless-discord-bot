from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from nameless.command.music_downloader.links.deezer import DeezerResolver
from nameless.command.music_downloader.links.html_og import HtmlOgResolver
from nameless.command.music_downloader.links.itunes import ItunesResolver
from nameless.command.music_downloader.links.router import get_resolver, resolve
from nameless.command.music_downloader.links.spotify import SpotifyResolver

if TYPE_CHECKING:
    from collections.abc import Mapping

# Spotify embed fixtures
_SPOTIFY_TRACK_PAYLOAD: Mapping[str, object] = {
    "props": {
        "pageProps": {
            "state": {
                "data": {
                    "entity": {
                        "type": "track",
                        "name": "Blinding Lights",
                        "id": "0VjIjW4GlUZAMYd2vXMi3b",
                        "title": "Blinding Lights",
                        "artists": [{"name": "The Weeknd", "uri": "spotify:artist:1Xyo4u8uXC1ZmMpatF05PJ"}],
                        "releaseDate": {"isoString": "2020-03-20T00:00:00Z"},
                        "duration": 200040,
                        "visualIdentity": {
                            "image": [
                                {
                                    "url": "https://image-cdn-ak.spotifycdn.com/image/ab67616d00001e028863bc11d2aa12b54f5aeb36"
                                }
                            ]
                        },
                    }
                }
            }
        }
    }
}

_SPOTIFY_TRACK_HTML: str = f"""
<!DOCTYPE html>
<html>
<head><title>Blinding Lights</title></head>
<body>
<script id="__NEXT_DATA__" type="application/json">{json.dumps(_SPOTIFY_TRACK_PAYLOAD)}</script>
</body>
</html>
"""

_SPOTIFY_ALBUM_PAYLOAD: Mapping[str, object] = {
    "props": {
        "pageProps": {
            "state": {
                "data": {
                    "entity": {
                        "type": "album",
                        "name": "After Hours",
                        "trackList": [
                            {"title": "Alone Again", "subtitle": "The Weeknd", "duration": 250000},
                            {"title": "Too Late", "subtitle": "The Weeknd", "duration": 239000},
                            {"title": "Hardest to Love", "subtitle": "The Weeknd", "duration": 211000},
                        ],
                    }
                }
            }
        }
    }
}

_SPOTIFY_ALBUM_HTML: str = f"""
<!DOCTYPE html>
<html>
<head><title>After Hours</title></head>
<body>
<script id="__NEXT_DATA__" type="application/json">{json.dumps(_SPOTIFY_ALBUM_PAYLOAD)}</script>
</body>
</html>
"""

# Deezer fixtures
_DEEZER_TRACK_PAYLOAD: Mapping[str, object] = {
    "id": 908604652,
    "title": "After Hours",
    "isrc": "USUG12000586",
    "duration": 362,
    "track_position": 13,
    "release_date": "2020-03-20",
    "artist": {"id": 4050205, "name": "The Weeknd"},
    "album": {
        "id": 137217782,
        "title": "After Hours",
        "cover_xl": "https://cdn-images.dzcdn.net/images/cover/fd00ebd6d30d7253f813dba3bb1c66a9/1000x1000-000000-80-0-0.jpg",
    },
}

_DEEZER_ALBUM_PAYLOAD: Mapping[str, object] = {
    "id": 137217782,
    "title": "After Hours",
    "release_date": "2020-03-20",
    "cover_xl": "https://cdn-images.dzcdn.net/images/cover/fd00ebd6d30d7253f813dba3bb1c66a9/1000x1000-000000-80-0-0.jpg",
    "tracks": {
        "data": [
            {
                "id": 908604532,
                "title": "Alone Again",
                "duration": 252,
                "track_position": 1,
                "artist": {"name": "The Weeknd"},
            },
            {
                "id": 908604542,
                "title": "Too Late",
                "duration": 239,
                "track_position": 2,
                "artist": {"name": "The Weeknd"},
            },
        ]
    },
}

# iTunes fixtures
_ITUNES_TRACK_PAYLOAD: Mapping[str, object] = {
    "wrapperType": "track",
    "kind": "song",
    "trackId": 1542842761,
    "trackName": "Blinding Lights (Remix)",
    "artistName": "The Weeknd & ROSALÍA",
    "collectionName": "Blinding Lights (Remix) - Single",
    "trackNumber": 1,
    "trackTimeMillis": 216123,
    "releaseDate": "2020-12-04T12:00:00Z",
    "artworkUrl100": "https://is1-ssl.mzstatic.com/image/thumb/Music115/v4/61/e7/3f/61e73f94-018d-5f50-50ec-8521952bc72e/20UM1IM11629.rgb.jpg/100x100bb.jpg",
}


@pytest.mark.parametrize(
    "url",
    [
        "https://open.spotify.com/track/0VjIjW4GlUZAMYd2vXMi3b",
        "https://spotify.link/abc123xyz",
        "https://deezer.com/track/908604652",
        "https://deezer.page.link/mN83j",
        "https://tidal.com/browse/track/12345",
        "https://listen.tidal.com/track/12345",
        "https://music.apple.com/us/album/blinding-lights-remix/1542842760?i=1542842761",
        "https://qobuz.com/us-en/album/after-hours/12345",
    ],
)
def test_router_resolves_known_hosts(url: str) -> None:
    resolver = resolve(url)
    assert resolver is not None
    assert get_resolver(url) is resolver


@pytest.mark.parametrize(
    "unknown_url",
    [
        "https://youtube.com/watch?v=fHI8X4OXluQ",
        "https://youtu.be/fHI8X4OXluQ",
        "https://soundcloud.com/artist/track",
        "https://bandcamp.com/track",
        "https://example.com/audio.mp3",
        "not_a_valid_url",
        "",
    ],
)
def test_router_returns_none_for_unknown_hosts(unknown_url: str) -> None:
    assert resolve(unknown_url) is None
    assert get_resolver(unknown_url) is None


def test_spotify_parse_track_embed() -> None:
    result = SpotifyResolver.parse_embed_html(_SPOTIFY_TRACK_HTML)
    assert result is not None
    assert not result.is_collection
    assert len(result.tracks) == 1

    track = result.tracks[0]
    assert track.title == "Blinding Lights"
    assert track.artists == ["The Weeknd"]
    assert track.duration_ms == 200040
    assert track.release_year == 2020
    assert track.source == "spotify"
    assert track.cover_url is not None


def test_spotify_parse_album_embed() -> None:
    result = SpotifyResolver.parse_embed_html(_SPOTIFY_ALBUM_HTML)
    assert result is not None
    assert result.is_collection
    assert result.collection_title == "After Hours"
    assert len(result.tracks) == 3

    assert result.tracks[0].title == "Alone Again"
    assert result.tracks[0].artists == ["The Weeknd"]
    assert result.tracks[0].track_number == 1
    assert result.tracks[0].duration_ms == 250000

    assert result.tracks[1].title == "Too Late"
    assert result.tracks[1].track_number == 2

    assert result.tracks[2].title == "Hardest to Love"
    assert result.tracks[2].track_number == 3


def test_spotify_parse_malformed_html() -> None:
    assert SpotifyResolver.parse_embed_html("<html><body>No next data</body></html>") is None
    assert SpotifyResolver.parse_embed_html('<script id="__NEXT_DATA__">invalid json</script>') is None
    assert SpotifyResolver.parse_embed_html('<script id="__NEXT_DATA__">{"props": {}}</script>') is None


def test_deezer_parse_track_payload() -> None:
    track = DeezerResolver.parse_track_payload(_DEEZER_TRACK_PAYLOAD)
    assert track is not None
    assert track.title == "After Hours"
    assert track.artists == ["The Weeknd"]
    assert track.album == "After Hours"
    assert track.isrc == "USUG12000586"
    assert track.duration_ms == 362000  # seconds converted to ms
    assert track.release_year == 2020
    assert track.track_number == 13
    assert track.source == "deezer"


def test_deezer_parse_album_payload() -> None:
    result = DeezerResolver.parse_album_payload(_DEEZER_ALBUM_PAYLOAD)
    assert result is not None
    assert result.is_collection
    assert result.collection_title == "After Hours"
    assert len(result.tracks) == 2

    assert result.tracks[0].title == "Alone Again"
    assert result.tracks[0].duration_ms == 252000
    assert result.tracks[0].track_number == 1

    assert result.tracks[1].title == "Too Late"
    assert result.tracks[1].duration_ms == 239000
    assert result.tracks[1].track_number == 2


def test_deezer_missing_fields_yield_none_never_key_error() -> None:
    incomplete_payload: Mapping[str, object] = {"id": 123}
    # missing title -> returns None
    assert DeezerResolver.parse_track_payload(incomplete_payload) is None

    # title present, missing everything else -> defaults to None/empty
    minimal_payload: Mapping[str, object] = {"title": "Minimal Song"}
    track = DeezerResolver.parse_track_payload(minimal_payload)
    assert track is not None
    assert track.title == "Minimal Song"
    assert track.artists == []
    assert track.duration_ms is None
    assert track.album is None
    assert track.isrc is None


def test_itunes_parse_track_payload() -> None:
    track = ItunesResolver.parse_track_payload(_ITUNES_TRACK_PAYLOAD)
    assert track is not None
    assert track.title == "Blinding Lights (Remix)"
    assert track.artists == ["The Weeknd & ROSALÍA"]
    assert track.album == "Blinding Lights (Remix) - Single"
    assert track.duration_ms == 216123
    assert track.track_number == 1
    assert track.release_year == 2020
    assert track.source == "apple_music"
    assert track.isrc is None
    assert track.cover_url is not None
    assert "600x600bb.jpg" in track.cover_url


def test_itunes_missing_fields_yield_none_never_key_error() -> None:
    assert ItunesResolver.parse_track_payload({}) is None
    minimal: Mapping[str, object] = {"trackName": "Song"}
    track = ItunesResolver.parse_track_payload(minimal)
    assert track is not None
    assert track.title == "Song"
    assert track.artists == []
    assert track.duration_ms is None


def test_html_og_resolver_tidal_fixture() -> None:
    tidal_html = """
    <!DOCTYPE html>
    <html>
    <head>
        <meta property="og:title" content="The Weeknd - Blinding Lights">
        <meta property="og:image" content="https://resources.tidal.com/images/cover.jpg">
    </head>
    <body></body>
    </html>
    """
    result = HtmlOgResolver.parse_html(tidal_html, source="tidal")
    assert result is not None
    assert not result.is_collection
    assert len(result.tracks) == 1

    track = result.tracks[0]
    assert track.title == "Blinding Lights"
    assert track.artists == ["The Weeknd"]
    assert track.source == "tidal"
    assert track.cover_url == "https://resources.tidal.com/images/cover.jpg"


def test_html_og_resolver_apple_music_fixture() -> None:
    apple_html = """
    <!DOCTYPE html>
    <html>
    <head>
        <meta property="og:title" content="Blinding Lights by The Weeknd on Apple Music">
    </head>
    <body></body>
    </html>
    """
    result = HtmlOgResolver.parse_html(apple_html, source="apple_music")
    assert result is not None
    track = result.tracks[0]
    assert track.title == "Blinding Lights"
    assert track.artists == ["The Weeknd"]
