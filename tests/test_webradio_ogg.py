from __future__ import annotations

import struct

import pytest
from nameless.command.webradio.ogg import (
    OGG_FLAG_BOS,
    OPUS_FRAME_SAMPLES,
    OPUS_SILENCE_FRAME,
    OggOpusWriter,
    build_lacing_segments,
    build_ogg_page,
    build_opus_head,
    build_opus_tags,
    ogg_crc32,
)


def _split_ogg_pages(blob: bytes) -> list[bytes]:
    pages: list[bytes] = []
    offset = 0
    while offset < len(blob):
        assert blob[offset : offset + 4] == b"OggS"
        seg_count = blob[offset + 26]
        body_len = sum(blob[offset + 27 : offset + 27 + seg_count])
        total = 27 + seg_count + body_len
        pages.append(blob[offset : offset + total])
        offset += total
    return pages


def test_opus_head_and_tags_format() -> None:
    head = build_opus_head()
    assert len(head) == 19
    assert head[:8] == b"OpusHead"
    version, channels, pre_skip, sample_rate, gain, mapping = struct.unpack("<BBHIhB", head[8:])
    assert version == 1
    assert channels == 2
    assert pre_skip == 312
    assert sample_rate == 48_000
    assert gain == 0
    assert mapping == 0

    tags = build_opus_tags(vendor="lavaradio", comments=("TITLE=Test Track",))
    assert tags[:8] == b"OpusTags"
    (vendor_len,) = struct.unpack_from("<I", tags, 8)
    assert tags[12 : 12 + vendor_len] == b"lavaradio"
    (comment_count,) = struct.unpack_from("<I", tags, 12 + vendor_len)
    assert comment_count == 1


def test_lacing_segments_handles_exact_255_multiple() -> None:
    assert build_lacing_segments(0) == b"\x00"
    assert build_lacing_segments(255) == b"\xff\x00"
    assert build_lacing_segments(510) == b"\xff\xff\x00"
    assert build_lacing_segments(260) == b"\xff\x05"

    with pytest.raises(ValueError, match="non-negative"):
        build_lacing_segments(-1)


def test_ogg_page_crc_matches_zeroed_checksum_recomputation() -> None:
    page = bytearray(
        build_ogg_page(
            packet=OPUS_SILENCE_FRAME,
            serial=0x1234ABCD,
            page_sequence=4,
            granule_position=3840,
            header_type=OGG_FLAG_BOS,
        )
    )
    (stored_crc,) = struct.unpack_from("<I", page, 22)
    page[22:26] = b"\x00\x00\x00\x00"
    assert stored_crc == ogg_crc32(bytes(page))


def test_ogg_opus_writer_builds_monotonic_stream() -> None:
    writer = OggOpusWriter(serial=42)
    headers = writer.build_headers()
    header_pages = _split_ogg_pages(headers)
    assert len(header_pages) == 2

    # page 0: BOS + OpusHead
    assert header_pages[0][5] == OGG_FLAG_BOS
    assert struct.unpack_from("<qII", header_pages[0], 6) == (0, 42, 0)
    assert header_pages[0][28:36] == b"OpusHead"

    # page 1: OpusTags
    assert struct.unpack_from("<qII", header_pages[1], 6) == (0, 42, 1)
    assert header_pages[1][28:36] == b"OpusTags"

    audio_1 = writer.next_audio_page(b"\x01\x02\x03")
    audio_2 = writer.next_audio_page(OPUS_SILENCE_FRAME)
    assert struct.unpack_from("<qII", audio_1, 6) == (OPUS_FRAME_SAMPLES, 42, 2)
    assert struct.unpack_from("<qII", audio_2, 6) == (OPUS_FRAME_SAMPLES * 2, 42, 3)

    with pytest.raises(RuntimeError, match="headers must be emitted"):
        writer.build_headers()
