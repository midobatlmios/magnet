"""Files a browser can show: pictures and PDFs (D55).

Apart from the fingerprints (``hashing.py``), the only place where Magnet reads more of a
file than its first bytes, and only when the user looks at it. The bytes go to the user's
own browser page and nowhere else: they are not stored, not logged and not used for any
decision.
"""

from __future__ import annotations

from pathlib import PureWindowsPath

from magnet.core.errors import MagnetError
from magnet.files.filetypes import sniff
from magnet.files.metadata import read_metadata, read_whole

MAX_BYTES = 64 * 1024 * 1024
_SIGNED = {
    "png": "image/png",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
    "pdf": "application/pdf",
}
# Kinds that sniff() does not name. The browser is told never to guess another type.
_NAMED = {
    ".bmp": "image/bmp",
    ".ico": "image/x-icon",
    ".avif": "image/avif",
    ".svg": "image/svg+xml",
}
_SHOWN = {".png", ".jpg", ".jpeg", ".gif", ".webp", *_NAMED}


def shows(path: str) -> str | None:
    """ "image", "pdf", or None when a browser cannot show it. Looks at the name only."""
    suffix = PureWindowsPath(path).suffix.casefold()
    return "pdf" if suffix == ".pdf" else "image" if suffix in _SHOWN else None


def content(path: str) -> tuple[bytes, str]:
    """The file and its type, decided by its first bytes and not by its name."""
    if shows(path) is None:
        raise MagnetError("this kind of file cannot be shown here")
    facts = read_metadata(path)
    if facts is None:
        raise MagnetError("this file is not there any more")
    if facts.placeholder:
        raise MagnetError("this file is only in the cloud; open it to download it")
    if facts.size > MAX_BYTES:
        raise MagnetError("this file is too big to show here; open it instead")
    data = read_whole(path, MAX_BYTES)
    if data is None:
        raise MagnetError("this file cannot be read now")
    signature = sniff(data[:16])
    if signature is not None and signature.name in _SIGNED:
        return data, _SIGNED[signature.name]
    named = _NAMED.get(PureWindowsPath(path).suffix.casefold())
    if named is None or (signature is not None and signature.name != "heif"):
        raise MagnetError("this file is not what its name says; open it instead")
    return data, named
