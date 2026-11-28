"""EXIF capture time and device for images (spec §5.5).

Separates camera photos (they carry when and on what they were taken, and
belong to no project by themselves) from fresh exports and screenshots (no
capture data, or an editing app as ``Software``).

A small, bounded parser instead of a dependency: only the first 256 KB are read
(through the full-sharing reader from M1.13), only a handful of tags are looked
at, offsets are bounds-checked and IFD chains are limited, so a corrupt or
hostile file cannot make it loop, allocate much, or raise.

Containers: JPEG (APP1 "Exif"), TIFF, PNG (``eXIf`` chunk), WebP (``EXIF``
chunk). HEIC/AVIF keep EXIF inside ISO-BMFF item boxes — not parsed in V1.

Times: EXIF stores local wall-clock time ("2026:11:28 14:03:22"). When an
``OffsetTimeOriginal`` tag is present the UTC instant is exact; otherwise the
machine's current time zone is assumed and ``tz_known`` is False.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone

from magnet.files.metadata import read_head

READ_BYTES = 256 * 1024
MAX_ENTRIES = 512  # per IFD; real ones have < 100
MAX_ASCII = 256  # longest string kept

TAG_MAKE = 0x010F
TAG_MODEL = 0x0110
TAG_SOFTWARE = 0x0131
TAG_DATETIME = 0x0132
TAG_EXIF_IFD = 0x8769
TAG_DATETIME_ORIGINAL = 0x9003
TAG_DATETIME_DIGITIZED = 0x9004
TAG_OFFSET_TIME = 0x9010
TAG_OFFSET_TIME_ORIGINAL = 0x9011

TYPE_ASCII = 2
TYPE_LONG = 4
TYPE_SHORT = 3


@dataclass(frozen=True, slots=True)
class ExifInfo:
    capture_ms: int | None  # UTC milliseconds
    capture_local: str | None  # as written in the file, e.g. "2026:11:28 14:03:22"
    tz_known: bool  # True if an offset tag made capture_ms exact
    make: str | None
    model: str | None
    software: str | None

    @property
    def device(self) -> str | None:
        if self.make and self.model and self.model.lower().startswith(self.make.lower()):
            return self.model  # e.g. make "Canon", model "Canon EOS R6"
        parts = [p for p in (self.make, self.model) if p]
        return " ".join(parts) or None

    @property
    def looks_like_camera_photo(self) -> bool:
        """Taken by a device (capture time + device), as opposed to an export or screenshot."""
        return self.capture_ms is not None and self.device is not None


# ------------------------------------------------------------------ containers


def _tiff_from_jpeg(data: bytes) -> bytes | None:
    if not data.startswith(b"\xff\xd8"):
        return None
    pos = 2
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            return None
        marker = data[pos + 1]
        if marker == 0xFF:  # padding
            pos += 1
            continue
        if marker in (0xD9, 0xDA):  # end of image / start of scan: no more metadata
            return None
        length = struct.unpack_from(">H", data, pos + 2)[0]
        if length < 2:
            return None
        body = data[pos + 4 : pos + 2 + length]
        if marker == 0xE1 and body.startswith(b"Exif\x00\x00"):
            return body[6:]
        pos += 2 + length
    return None


def _tiff_from_png(data: bytes) -> bytes | None:
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return None
    pos = 8
    while pos + 8 <= len(data):
        length = struct.unpack_from(">I", data, pos)[0]
        kind = data[pos + 4 : pos + 8]
        if kind == b"eXIf":
            return data[pos + 8 : pos + 8 + length]
        if kind == b"IDAT" or kind == b"IEND":  # eXIf must come before image data
            return None
        pos += 12 + length
    return None


def _tiff_from_webp(data: bytes) -> bytes | None:
    if not (data[:4] == b"RIFF" and data[8:12] == b"WEBP"):
        return None
    pos = 12
    while pos + 8 <= len(data):
        kind = data[pos : pos + 4]
        length = struct.unpack_from("<I", data, pos + 4)[0]
        if kind == b"EXIF":
            body = data[pos + 8 : pos + 8 + length]
            return body[6:] if body.startswith(b"Exif\x00\x00") else body
        pos += 8 + length + (length & 1)
    return None


def find_tiff(data: bytes) -> bytes | None:
    """The TIFF/EXIF block inside an image file's leading bytes, if any."""
    if data[:4] in (b"II*\x00", b"MM\x00*"):
        return data
    for extract in (_tiff_from_jpeg, _tiff_from_png, _tiff_from_webp):
        try:
            found = extract(data)
        except struct.error:
            found = None
        if found:
            return found
    return None


# ------------------------------------------------------------------ TIFF / IFD


def _read_ifd(tiff: bytes, offset: int, order: str) -> dict[int, tuple[int, int, bytes]]:
    """tag -> (type, count, raw value bytes) for one IFD; empty on any inconsistency."""
    entries: dict[int, tuple[int, int, bytes]] = {}
    if offset < 8 or offset + 2 > len(tiff):
        return entries
    count = struct.unpack_from(order + "H", tiff, offset)[0]
    if count > MAX_ENTRIES:
        return entries
    for i in range(count):
        e = offset + 2 + 12 * i
        if e + 12 > len(tiff):
            break
        tag, typ, n = struct.unpack_from(order + "HHI", tiff, e)
        size = {TYPE_ASCII: 1, TYPE_SHORT: 2, TYPE_LONG: 4}.get(typ, 0) * n
        if size == 0:
            continue
        if size <= 4:
            raw = tiff[e + 8 : e + 8 + size]
        else:
            ptr = struct.unpack_from(order + "I", tiff, e + 8)[0]
            if ptr + size > len(tiff) or size > MAX_ASCII * 4:
                continue
            raw = tiff[ptr : ptr + size]
        entries[tag] = (typ, n, raw)
    return entries


def _ascii(entry: tuple[int, int, bytes] | None) -> str | None:
    if entry is None or entry[0] != TYPE_ASCII:
        return None
    text = entry[2].split(b"\x00", 1)[0][:MAX_ASCII].decode("utf-8", errors="replace").strip()
    return text or None


def _long(entry: tuple[int, int, bytes] | None, order: str) -> int | None:
    if entry is None:
        return None
    typ, _n, raw = entry
    if typ == TYPE_LONG and len(raw) >= 4:
        return int(struct.unpack_from(order + "I", raw)[0])
    if typ == TYPE_SHORT and len(raw) >= 2:
        return int(struct.unpack_from(order + "H", raw)[0])
    return None


def _parse_offset(text: str | None) -> timezone | None:
    """'+01:00' / '-05:30' -> timezone."""
    if not text or len(text) < 6 or text[0] not in "+-" or text[3] != ":":
        return None
    try:
        hours, minutes = int(text[1:3]), int(text[4:6])
    except ValueError:
        return None
    if hours > 14 or minutes > 59:
        return None
    delta = timedelta(hours=hours, minutes=minutes)
    return timezone(delta if text[0] == "+" else -delta)


def _to_utc_ms(local: str | None, tz: timezone | None) -> tuple[int | None, bool]:
    if not local:
        return None, False
    try:
        naive = datetime.strptime(local[:19], "%Y:%m:%d %H:%M:%S")  # noqa: DTZ007
    except ValueError:
        return None, False  # e.g. "0000:00:00 00:00:00" from cameras without a clock
    if naive.year < 1990:
        return None, False  # unset camera clocks default to 1970/1980
    if tz is not None:
        return int(naive.replace(tzinfo=tz).timestamp() * 1000), True
    return int(naive.astimezone(UTC).timestamp() * 1000), False  # machine's zone assumed


def parse_tiff(tiff: bytes) -> ExifInfo | None:
    if len(tiff) < 8:
        return None
    order = {b"II": "<", b"MM": ">"}.get(tiff[:2])
    if order is None or struct.unpack_from(order + "H", tiff, 2)[0] != 42:
        return None
    ifd0 = _read_ifd(tiff, struct.unpack_from(order + "I", tiff, 4)[0], order)
    exif_ptr = _long(ifd0.get(TAG_EXIF_IFD), order)
    sub = _read_ifd(tiff, exif_ptr, order) if exif_ptr else {}
    local = (
        _ascii(sub.get(TAG_DATETIME_ORIGINAL))
        or _ascii(sub.get(TAG_DATETIME_DIGITIZED))
        or _ascii(ifd0.get(TAG_DATETIME))
    )
    offset_text = _ascii(sub.get(TAG_OFFSET_TIME_ORIGINAL)) or _ascii(sub.get(TAG_OFFSET_TIME))
    capture_ms, tz_known = _to_utc_ms(local, _parse_offset(offset_text))
    info = ExifInfo(
        capture_ms=capture_ms,
        capture_local=local[:19] if local else None,
        tz_known=tz_known,
        make=_ascii(ifd0.get(TAG_MAKE)),
        model=_ascii(ifd0.get(TAG_MODEL)),
        software=_ascii(ifd0.get(TAG_SOFTWARE)),
    )
    if not any((info.capture_local, info.make, info.model, info.software)):
        return None
    return info


def parse_exif(data: bytes) -> ExifInfo | None:
    """EXIF from an image file's leading bytes; None if there is none. Never raises."""
    try:
        tiff = find_tiff(data)
        return parse_tiff(tiff) if tiff else None
    except (struct.error, ValueError, OverflowError):
        return None


def read_exif(path: str) -> ExifInfo | None:
    """Read at most 256 KB of ``path`` (full sharing) and parse its EXIF."""
    data = read_head(path, READ_BYTES)
    return parse_exif(data) if data else None
