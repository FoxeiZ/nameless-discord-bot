"""Pure-Python Ogg/Opus page muxer for 48 kHz Opus packets."""

from __future__ import annotations

import struct
from functools import lru_cache
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Sequence

OGG_CRC_POLYNOMIAL: Final[int] = 0x04C11DB7
OGG_HEADER_STRUCT: Final[struct.Struct] = struct.Struct("<4sBBqIIIB")
OPUS_HEAD_STRUCT: Final[struct.Struct] = struct.Struct("<8sBBHIhB")

OPUS_SAMPLE_RATE: Final[int] = 48_000
OPUS_FRAME_SAMPLES: Final[int] = 960
OPUS_FRAME_DURATION_MS: Final[int] = 20
OPUS_SILENCE_FRAME: Final[bytes] = b"\xf8\xff\xfe"

OGG_FLAG_NONE: Final[int] = 0x00
OGG_FLAG_BOS: Final[int] = 0x02
OGG_FLAG_EOS: Final[int] = 0x04


@lru_cache(maxsize=1)
def _ogg_crc_table() -> tuple[int, ...]:
    table: list[int] = []
    for index in range(256):
        crc = index << 24
        for _ in range(8):
            crc = ((crc << 1) ^ OGG_CRC_POLYNOMIAL) & 0xFFFFFFFF if (crc & 0x80000000) else (crc << 1) & 0xFFFFFFFF
        table.append(crc)
    return tuple(table)


def ogg_crc32(data: bytes) -> int:
    """Compute the unreflected Ogg CRC-32 checksum over ``data``."""
    table = _ogg_crc_table()
    crc = 0
    for byte in data:
        crc = ((crc << 8) ^ table[((crc >> 24) & 0xFF) ^ byte]) & 0xFFFFFFFF
    return crc


def build_lacing_segments(packet_size: int) -> bytes:
    """Encode an Ogg segment table for a single packet."""
    if packet_size < 0:
        raise ValueError(f"packet_size must be non-negative, got {packet_size}")

    full_segments, remainder = divmod(packet_size, 255)
    segment_count = full_segments + 1
    if segment_count > 255:
        raise ValueError(f"packet_size {packet_size} exceeds single Ogg page capacity")

    return (b"\xff" * full_segments) + bytes((remainder,))


def build_opus_head(
    *,
    channels: int = 2,
    pre_skip: int = 312,
    input_sample_rate: int = OPUS_SAMPLE_RATE,
    output_gain: int = 0,
) -> bytes:
    """Build an RFC 7845 OpusHead identification header packet."""
    if not 1 <= channels <= 255:
        raise ValueError(f"channels must be between 1 and 255, got {channels}")
    return OPUS_HEAD_STRUCT.pack(
        b"OpusHead",
        1,
        channels,
        pre_skip & 0xFFFF,
        input_sample_rate & 0xFFFFFFFF,
        output_gain,
        0,
    )


def build_opus_tags(*, vendor: str = "lavaradio", comments: Sequence[str] = ()) -> bytes:
    """Build an RFC 7845 OpusTags comment header packet."""
    vendor_bytes = vendor.encode("utf-8")
    encoded_comments = [comment.encode("utf-8") for comment in comments]
    chunks: list[bytes] = [
        b"OpusTags",
        struct.pack("<I", len(vendor_bytes)),
        vendor_bytes,
        struct.pack("<I", len(encoded_comments)),
    ]
    for comment_bytes in encoded_comments:
        chunks.append(struct.pack("<I", len(comment_bytes)))
        chunks.append(comment_bytes)
    return b"".join(chunks)


def build_ogg_page(
    *,
    packet: bytes,
    serial: int,
    page_sequence: int,
    granule_position: int,
    header_type: int = OGG_FLAG_NONE,
) -> bytes:
    """Wrap a single packet into a checksummed OggS page."""
    segtable = build_lacing_segments(len(packet))
    raw_header = OGG_HEADER_STRUCT.pack(
        b"OggS",
        0,
        header_type & 0xFF,
        granule_position,
        serial & 0xFFFFFFFF,
        page_sequence & 0xFFFFFFFF,
        0,
        len(segtable),
    )
    page = bytearray(raw_header)
    page.extend(segtable)
    page.extend(packet)
    checksum = ogg_crc32(bytes(page))
    struct.pack_into("<I", page, 22, checksum)
    return bytes(page)


class OggOpusWriter:
    """Stateful per-listener Ogg/Opus page serializer."""

    __slots__ = ("_granule_position", "_page_sequence", "_serial")

    def __init__(self, *, serial: int) -> None:
        self._serial = serial & 0xFFFFFFFF
        self._page_sequence = 0
        self._granule_position = 0

    @property
    def serial(self) -> int:
        return self._serial

    def build_headers(self, *, vendor: str = "lavaradio", comments: Sequence[str] = ()) -> bytes:
        """Build the initial BOS OpusHead and OpusTags pages."""
        if self._page_sequence != 0:
            raise RuntimeError("Ogg headers must be emitted before audio pages")

        head_page = build_ogg_page(
            packet=build_opus_head(),
            serial=self._serial,
            page_sequence=0,
            granule_position=0,
            header_type=OGG_FLAG_BOS,
        )
        tags_page = build_ogg_page(
            packet=build_opus_tags(vendor=vendor, comments=comments),
            serial=self._serial,
            page_sequence=1,
            granule_position=0,
            header_type=OGG_FLAG_NONE,
        )
        self._page_sequence = 2
        return head_page + tags_page

    def next_audio_page(self, opus_packet: bytes, *, frame_samples: int = OPUS_FRAME_SAMPLES) -> bytes:
        """Wrap one Opus packet into the next sequential OggS page."""
        if self._page_sequence < 2:
            raise RuntimeError("Ogg headers must be built before audio pages")

        self._granule_position += frame_samples
        page = build_ogg_page(
            packet=opus_packet,
            serial=self._serial,
            page_sequence=self._page_sequence,
            granule_position=self._granule_position,
            header_type=OGG_FLAG_NONE,
        )
        self._page_sequence += 1
        return page
