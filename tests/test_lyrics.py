from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
from nameless.command.music_downloader.lyrics import PROVIDER_CLASSES, get_lyrics
from nameless.command.music_downloader.lyrics.lrclib import LrcLibLyrics
from nameless.command.music_downloader.lyrics.musixmatch import MusixMatchLyrics
from nameless.command.music_downloader.lyrics.shazam import ShazamLyrics
from nameless.command.music_downloader.lyrics.spoti import SpotifyLyrics
from nameless.command.music_downloader.lyrics.youtubemusic import (
    YouTubeMusicLyrics,
    extract_lyrics_browse_id,
    extract_lyrics_text,
)


def test_lrclib_lyrics():
    session_mock = MagicMock()
    response_mock = MagicMock()
    response_mock.json.return_value = [
        {
            "track_name": "Title",
            "artist_name": "Artist",
            "syncedLyrics": "[00:10.00] Synced Lyrics\n[00:15.00] Line 2",
            "plainLyrics": "Plain Lyrics\nLine 2",
        }
    ]
    session_mock.get.return_value = response_mock

    lyrics = LrcLibLyrics("Title", "Artist", session=session_mock)
    assert lyrics.get_synced() == "[00:10.00] Synced Lyrics\n[00:15.00] Line 2"
    assert lyrics.get_unsynced() == "Plain Lyrics\nLine 2"


def test_lrclib_accepts_official_video_suffix():
    session_mock = MagicMock()
    response_mock = MagicMock()
    response_mock.json.return_value = [
        {
            "track_name": "Title (Official Video)",
            "artist_name": "Artist",
            "duration": 200,
            "syncedLyrics": "[00:10.00] Synced Lyrics",
            "plainLyrics": "Plain Lyrics",
        }
    ]
    session_mock.get.return_value = response_mock

    lyrics = LrcLibLyrics("Title", "Artist", session=session_mock)
    assert lyrics.get_synced() == "[00:10.00] Synced Lyrics"
    assert lyrics.get_unsynced() == "Plain Lyrics"


def test_musixmatch_lyrics():
    session_mock = MagicMock()

    # first request gets token
    token_response = MagicMock()
    token_response.json.return_value = {
        "message": {
            "header": {"status_code": 200},
            "body": {"user_token": "fake_token"},
        }
    }

    # second request gets subtitles/lyrics macro call
    macro_response = MagicMock()
    macro_response.json.return_value = {
        "message": {
            "header": {"status_code": 200},
            "body": {
                "macro_calls": {
                    "matcher.track.get": {
                        "message": {
                            "header": {"status_code": 200},
                            "body": {
                                "track": {
                                    "track_name": "Title",
                                    "artist_name": "Artist",
                                    "track_length": 200,
                                }
                            },
                        }
                    },
                    "track.lyrics.get": {
                        "message": {
                            "header": {"status_code": 200},
                            "body": {
                                "lyrics": {
                                    "lyrics_body": "MusixMatch Unsynced Lyrics\nLine 2",
                                    "restricted": False,
                                }
                            },
                        }
                    },
                    "track.subtitles.get": {
                        "message": {
                            "header": {"status_code": 200},
                            "body": {
                                "subtitle_list": [
                                    {
                                        "subtitle": {
                                            "subtitle_body": json.dumps(
                                                [
                                                    {
                                                        "time": {"minutes": 0, "seconds": 10, "hundredths": 0},
                                                        "text": "MusixMatch Synced Lyrics",
                                                    },
                                                    {
                                                        "time": {"minutes": 0, "seconds": 15, "hundredths": 0},
                                                        "text": "Line 2",
                                                    },
                                                ]
                                            )
                                        }
                                    }
                                ]
                            },
                        }
                    },
                }
            },
        }
    }

    session_mock.get.side_effect = [token_response, macro_response, macro_response]

    # reset class token to ensure it calls token endpoint
    MusixMatchLyrics.token = None

    lyrics = MusixMatchLyrics("Title", "Artist", session=session_mock)
    assert lyrics.get_synced() == "[00:10.00]MusixMatch Synced Lyrics\n[00:15.00]Line 2"
    assert lyrics.get_unsynced() == "MusixMatch Unsynced Lyrics\nLine 2"


def test_musixmatch_rejects_mismatched_track():
    session_mock = MagicMock()
    token_response = MagicMock()
    token_response.json.return_value = {
        "message": {
            "header": {"status_code": 200},
            "body": {"user_token": "fake_token"},
        }
    }
    macro_response = MagicMock()
    macro_response.json.return_value = {
        "message": {
            "header": {"status_code": 200},
            "body": {
                "macro_calls": {
                    "matcher.track.get": {
                        "message": {
                            "header": {"status_code": 200},
                            "body": {
                                "track": {
                                    "track_name": "Different Song",
                                    "artist_name": "Different Artist",
                                    "track_length": 200,
                                }
                            },
                        }
                    },
                    "track.lyrics.get": {
                        "message": {
                            "header": {"status_code": 200},
                            "body": {"lyrics": {"lyrics_body": "Wrong lyrics", "restricted": False}},
                        }
                    },
                    "track.subtitles.get": {"message": {"header": {"status_code": 200}, "body": {}}},
                }
            },
        }
    }
    session_mock.get.side_effect = [token_response, macro_response, macro_response]
    MusixMatchLyrics.token = None

    lyrics = MusixMatchLyrics("Title", "Artist", session=session_mock)
    assert lyrics.get_synced() is None
    assert lyrics.get_unsynced() is None


def test_youtubemusic_lyrics_extracts_unsynced_text():
    next_payload = {
        "contents": {
            "singleColumnMusicWatchNextResultsRenderer": {
                "tabbedRenderer": {
                    "watchNextTabbedResultsRenderer": {
                        "tabs": [
                            {"tabRenderer": {"title": "Related"}},
                            {
                                "tabRenderer": {
                                    "title": "Lyrics",
                                    "endpoint": {"browseEndpoint": {"browseId": "MPLYt_test"}},
                                }
                            },
                        ]
                    }
                }
            }
        }
    }
    browse_payload = {
        "contents": {
            "sectionListRenderer": {
                "contents": [
                    {
                        "musicDescriptionShelfRenderer": {
                            "description": {"runs": [{"text": "Line one"}, {"text": "\nLine two"}]}
                        }
                    }
                ]
            }
        }
    }

    next_response = MagicMock()
    next_response.json.return_value = next_payload
    browse_response = MagicMock()
    browse_response.json.return_value = browse_payload
    session_mock = MagicMock()
    session_mock.post.side_effect = [next_response, browse_response]

    lyrics = YouTubeMusicLyrics("Title", "Artist", session=session_mock, video_id="abc123")
    assert lyrics.get_synced() is None
    assert lyrics.get_unsynced() == "Line one\nLine two"
    assert extract_lyrics_browse_id(next_payload) == "MPLYt_test"
    assert extract_lyrics_text(browse_payload) == "Line one\nLine two"


def test_youtubemusic_lyrics_returns_none_without_video_id():
    session_mock = MagicMock()
    lyrics = YouTubeMusicLyrics("Title", "Artist", session=session_mock)
    assert lyrics.get_synced() is None
    assert lyrics.get_unsynced() is None
    assert not session_mock.post.called


def test_youtubemusic_provider_is_registered() -> None:
    assert PROVIDER_CLASSES["youtubemusic"] is YouTubeMusicLyrics


def test_shazam_lyrics():
    session_mock = MagicMock()

    # 1st response (search GB): succeeds
    search_gb = MagicMock()
    search_gb.json.return_value = {
        "results": {
            "songs": {
                "data": [
                    {"id": "12345", "attributes": {"name": "Title", "hasLyrics": True, "hasTimeSyncedLyrics": True}}
                ]
            }
        }
    }

    # 2nd response (search JP): empty to trigger ValueError and continue
    search_jp = MagicMock()
    search_jp.json.return_value = {}

    # 3rd response (canonical page check): redirect matching canonical url regex
    redirect_response = MagicMock()
    redirect_response.text = '<link rel="canonical" href="https://www.shazam.com/song/canonical-url">'

    # 4th response (song page content): contains ld+json and synced lyrics pattern
    page_response = MagicMock()
    page_response.text = (
        '<script type="application/ld+json">\n'
        '{"recordingOf": {"lyrics": {"text": "Shazam Unsynced Lyrics\\nLine 2"}}}\n'
        "</script>\n"
        'self.__next_f.push([1,"5:[{\\"lyricLines\\":[{\\"startTimeInSeconds\\":\\"10.0\\",\\"content\\":\\"Synced Shazam Lyric Line\\"}]}]"])\n'
    )

    session_mock.get.side_effect = [search_gb, search_jp, redirect_response, page_response]

    lyrics = ShazamLyrics("Title", "Artist", session=session_mock)
    assert lyrics.get_synced() == "[00:10.00] Synced Shazam Lyric Line"
    assert lyrics.get_unsynced() == "Shazam Unsynced Lyrics\nLine 2"


def test_spotify_lyrics_with_id():
    session_mock = MagicMock()
    response_mock = MagicMock()
    response_mock.status_code = 200
    response_mock.json.return_value = {"lyrics": "Spotify Lyrics\nLine 2"}
    session_mock.get.return_value = response_mock

    lyrics = SpotifyLyrics("Title", "Artist", spotify_id="12345", session=session_mock)
    assert lyrics.get_synced() is None
    assert lyrics.get_unsynced() == "Spotify Lyrics\nLine 2"


def test_spotify_lyrics_without_id():
    session_mock = MagicMock()
    lyrics = SpotifyLyrics("Title", "Artist", session=session_mock)
    assert lyrics.get_synced() is None
    assert lyrics.get_unsynced() is None
    assert not session_mock.get.called


def test_get_lyrics_fallback():
    mock_shazam = MagicMock()
    mock_shazam_inst = mock_shazam.return_value
    mock_shazam_inst.get_synced.return_value = None
    mock_shazam_inst.get_unsynced.return_value = None

    mock_musixmatch = MagicMock()
    mock_musixmatch_inst = mock_musixmatch.return_value
    mock_musixmatch_inst.get_synced.return_value = "MusixMatch Synced"

    mock_classes = {
        "shazam": mock_shazam,
        "musixmatch": mock_musixmatch,
    }

    with patch.dict("nameless.command.music_downloader.lyrics.PROVIDER_CLASSES", mock_classes, clear=True):
        res = get_lyrics("Title", "Artist")
        assert res == "MusixMatch Synced"


def test_real_youtubemusic_lyrics_api(run_lyrics_api: Any) -> None:
    session = httpx.Client(http2=True)
    try:
        provider = YouTubeMusicLyrics("Blinding Lights", "The Weeknd", session=session, video_id="fHI8X4OXluQ")
        text = provider.get_unsynced()
        assert text
        assert len(text) > 100
    finally:
        session.close()


def test_real_lyrics_api(run_lyrics_api: Any) -> None:
    session = httpx.Client(http2=True)
    success_providers: list[str] = []

    try:
        lrclib_prov = LrcLibLyrics("Blinding Lights", "The Weeknd", session=session)
        lyrics_lrc = lrclib_prov.get_synced() or lrclib_prov.get_unsynced()
        if lyrics_lrc:
            success_providers.append("LrcLib")
    except Exception as e:
        print(f"LrcLib real API call failed: {e}")

    try:
        musixmatch_prov = MusixMatchLyrics("Blinding Lights", "The Weeknd", session=session)
        lyrics_mm = musixmatch_prov.get_synced() or musixmatch_prov.get_unsynced()
        if lyrics_mm:
            success_providers.append("MusixMatch")
    except Exception as e:
        print(f"MusixMatch real API call failed: {e}")

    try:
        shazam_prov = ShazamLyrics("Blinding Lights", "The Weeknd", session=session)
        lyrics_shazam = shazam_prov.get_synced() or shazam_prov.get_unsynced()
        if lyrics_shazam:
            success_providers.append("Shazam")
    except Exception as e:
        print(f"Shazam real API call failed: {e}")

    try:
        spotify_prov = SpotifyLyrics(
            "Blinding Lights", "The Weeknd", spotify_id="0VjIjW4GlUZAMYd2vXMi3b", session=session
        )
        lyrics_spoti = spotify_prov.get_synced() or spotify_prov.get_unsynced()
        if lyrics_spoti:
            success_providers.append("Spotify")
    except Exception as e:
        print(f"Spotify real API call failed: {e}")

    assert len(success_providers) > 0, "No lyrics providers returned results."
    print(f"Successfully fetched lyrics from: {', '.join(success_providers)}")
