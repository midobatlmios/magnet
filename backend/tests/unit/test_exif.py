"""M1.18: EXIF capture time and device from fixture images."""

from __future__ import annotations

import struct
import zlib
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from magnet.origin.exif import (
    TAG_DATETIME,
    TAG_DATETIME_ORIGINAL,
    TAG_EXIF_IFD,
    TAG_MAKE,
    TAG_MODEL,
    TAG_OFFSET_TIME_ORIGINAL,
    TAG_SOFTWARE,
    parse_exif,
    read_exif,
)

# ------------------------------------------------------------------ fixture builder


def build_tiff(ifd0: dict[int, str], exif: dict[int, str] | None = None, order: str = "<") -> bytes:
    """A real TIFF/EXIF block: IFD0 (+ Exif sub-IFD) with ASCII values."""

    def ifd_size(tags: dict[int, str], extra: int) -> int:
        return 2 + 12 * (len(tags) + extra) + 4

    ifd0_off = 8
    exif_off = ifd0_off + ifd_size(ifd0, 1 if exif else 0)
    data_off = exif_off + (ifd_size(exif, 0) if exif else 0)
    data = b""

    def entries(tags: dict[int, str]) -> bytes:
        nonlocal data
        out = b""
        for tag, text in sorted(tags.items()):
            raw = text.encode() + b"\x00"
            if len(raw) <= 4:
                value = raw.ljust(4, b"\x00")
            else:
                value = struct.pack(order + "I", data_off + len(data))
                data += raw
            out += struct.pack(order + "HHI", tag, 2, len(raw)) + value
        return out

    e0 = entries(ifd0)
    if exif:
        e0 += struct.pack(order + "HHII", TAG_EXIF_IFD, 4, 1, exif_off)
    count0 = len(ifd0) + (1 if exif else 0)
    block = struct.pack(order + "H", count0) + e0 + b"\x00\x00\x00\x00"
    if exif:
        block += struct.pack(order + "H", len(exif)) + entries(exif) + b"\x00\x00\x00\x00"
    head = (b"II" if order == "<" else b"MM") + struct.pack(order + "HI", 42, ifd0_off)
    return head + block + data


def jpeg(tiff: bytes) -> bytes:
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    app1_body = b"Exif\x00\x00" + tiff
    app1 = b"\xff\xe1" + struct.pack(">H", len(app1_body) + 2) + app1_body
    sos = b"\xff\xda" + struct.pack(">H", 2)
    return b"\xff\xd8" + app0 + app1 + sos + bytes(64) + b"\xff\xd9"


def png(tiff: bytes) -> bytes:
    def chunk(kind: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
        )

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"eXIf", tiff)
        + chunk(b"IDAT", b"x")
        + chunk(b"IEND", b"")
    )


def webp(tiff: bytes) -> bytes:
    exif = b"EXIF" + struct.pack("<I", len(tiff)) + tiff + (b"\x00" if len(tiff) & 1 else b"")
    vp8 = b"VP8 " + struct.pack("<I", 4) + b"\x00\x00\x00\x00"
    body = b"WEBP" + vp8 + exif
    return b"RIFF" + struct.pack("<I", len(body)) + body


PHONE = {TAG_MAKE: "samsung", TAG_MODEL: "SM-S918B", TAG_SOFTWARE: "S918BXXU1AWBD"}
PHONE_EXIF = {TAG_DATETIME_ORIGINAL: "2026:11:20 18:45:10", TAG_OFFSET_TIME_ORIGINAL: "+01:00"}
EXPECTED_UTC = datetime(2026, 11, 20, 17, 45, 10, tzinfo=UTC)


# ------------------------------------------------------------------ fixtures


@pytest.mark.parametrize("order", ["<", ">"], ids=["little-endian", "big-endian"])
@pytest.mark.parametrize(
    "wrap", [jpeg, png, webp, lambda t: t], ids=["jpeg", "png", "webp", "tiff"]
)
def test_phone_photo_in_every_container(order: str, wrap: object) -> None:
    data = wrap(build_tiff(PHONE, PHONE_EXIF, order))  # type: ignore[operator]
    info = parse_exif(data)
    assert info is not None
    assert info.capture_ms == int(EXPECTED_UTC.timestamp() * 1000)
    assert info.capture_local == "2026:11:20 18:45:10"
    assert info.tz_known is True
    assert (info.make, info.model, info.device) == ("samsung", "SM-S918B", "samsung SM-S918B")
    assert info.looks_like_camera_photo


def test_device_does_not_repeat_the_make() -> None:
    info = parse_exif(
        jpeg(
            build_tiff(
                {TAG_MAKE: "Canon", TAG_MODEL: "Canon EOS R6"},
                {TAG_DATETIME_ORIGINAL: "2025:06:01 10:00:00"},
            )
        )
    )
    assert info is not None and info.device == "Canon EOS R6"


def test_without_offset_assumes_local_zone() -> None:
    info = parse_exif(
        jpeg(
            build_tiff(
                {TAG_MAKE: "Apple", TAG_MODEL: "iPhone 15"},
                {TAG_DATETIME_ORIGINAL: "2026:01:15 09:30:00"},
            )
        )
    )
    assert info is not None and info.tz_known is False
    local = datetime(2026, 1, 15, 9, 30).astimezone()
    assert info.capture_ms == int(local.timestamp() * 1000)


def test_negative_offset() -> None:
    info = parse_exif(
        jpeg(
            build_tiff(
                PHONE,
                {TAG_DATETIME_ORIGINAL: "2026:11:20 18:45:10", TAG_OFFSET_TIME_ORIGINAL: "-05:30"},
            )
        )
    )
    expected = datetime(2026, 11, 20, 18, 45, 10, tzinfo=timezone(-timedelta(hours=5, minutes=30)))
    assert info is not None and info.capture_ms == int(expected.timestamp() * 1000)


def test_falls_back_to_ifd0_datetime() -> None:
    info = parse_exif(jpeg(build_tiff({TAG_DATETIME: "2024:03:02 11:12:13", TAG_MAKE: "NIKON"})))
    assert info is not None and info.capture_local == "2024:03:02 11:12:13"


def test_exported_image_is_not_a_camera_photo() -> None:
    """Photoshop export: software and an edit time, but no device."""
    info = parse_exif(
        jpeg(
            build_tiff(
                {
                    TAG_SOFTWARE: "Adobe Photoshop 25.0 (Windows)",
                    TAG_DATETIME: "2026:11:28 10:00:00",
                }
            )
        )
    )
    assert info is not None
    assert info.software == "Adobe Photoshop 25.0 (Windows)"
    assert info.device is None and not info.looks_like_camera_photo


@pytest.mark.parametrize("bad_time", ["0000:00:00 00:00:00", "1970:01:01 00:00:00", "garbage", ""])
def test_unset_or_broken_camera_clock(bad_time: str) -> None:
    info = parse_exif(
        jpeg(
            build_tiff(
                {TAG_MAKE: "GoPro", TAG_MODEL: "HERO9"},
                {TAG_DATETIME_ORIGINAL: bad_time} if bad_time else None,
            )
        )
    )
    assert info is not None and info.capture_ms is None
    assert info.device == "GoPro HERO9" and not info.looks_like_camera_photo


# ------------------------------------------------------------------ no EXIF / corrupt


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\xff\xd8\xff\xdb\x00\x04\x00\x00\xff\xda",  # JPEG with no APP1 before the image data
        b"\x89PNG\r\n\x1a\n" + bytes(40),  # screenshot-like PNG without eXIf
        b"%PDF-1.7",
        b"II*\x00\xff\xff\xff\xff",  # IFD offset far beyond the data
        b"MM\x00*\x00\x00\x00\x08\xff\xff",  # absurd entry count
        jpeg(build_tiff(PHONE, PHONE_EXIF))[:40],  # truncated mid-segment
    ],
)
def test_no_or_corrupt_exif_is_none(data: bytes) -> None:
    assert parse_exif(data) is None


def test_pointer_outside_block_is_skipped_not_fatal() -> None:
    tiff = bytearray(build_tiff(PHONE, PHONE_EXIF))
    # Corrupt the Make entry's value pointer to point far outside the block.
    pos = tiff.find(struct.pack("<HH", TAG_MAKE, 2))
    tiff[pos + 8 : pos + 12] = struct.pack("<I", 10_000_000)
    info = parse_exif(bytes(tiff))
    assert info is not None and info.make is None and info.model == "SM-S918B"


def test_long_strings_are_capped() -> None:
    info = parse_exif(build_tiff({TAG_SOFTWARE: "x" * 200, TAG_MAKE: "y" * 2_000}))
    assert info is not None and info.software == "x" * 200 and info.make is None


# ------------------------------------------------------------------ from disk


def test_read_exif_from_file(tmp_path: Path) -> None:
    f = tmp_path / "IMG_20261120_184510.jpg"
    f.write_bytes(jpeg(build_tiff(PHONE, PHONE_EXIF)) + bytes(2_000_000))  # 2 MB image body
    info = read_exif(str(f))
    assert info is not None and info.looks_like_camera_photo
    assert read_exif(str(tmp_path / "missing.jpg")) is None
