"""File type: from the extension, confirmed by the file's first bytes (spec §5.3 step 5).

Pure data and logic (no I/O). Categories match the search vocabulary of spec §7
("screenshots, PDFs, images, documents, archives, videos, code") plus a few more
that help attribution (spreadsheet, presentation, design, audio, …).
"""

from __future__ import annotations

from dataclasses import dataclass

CATEGORIES = (
    "image",
    "pdf",
    "document",
    "spreadsheet",
    "presentation",
    "archive",
    "video",
    "audio",
    "code",
    "design",
    "executable",
    "font",
    "database",
    "other",
)

_EXT: dict[str, tuple[str, ...]] = {
    "image": (
        "png",
        "jpg",
        "jpeg",
        "gif",
        "webp",
        "bmp",
        "tif",
        "tiff",
        "heic",
        "heif",
        "svg",
        "ico",
        "avif",
    ),
    "pdf": ("pdf",),
    "document": ("doc", "docx", "odt", "rtf", "txt", "md", "pages", "tex", "epub"),
    "spreadsheet": ("xls", "xlsx", "xlsm", "ods", "csv", "tsv", "numbers"),
    "presentation": ("ppt", "pptx", "odp", "key"),
    "archive": ("zip", "7z", "rar", "tar", "gz", "tgz", "bz2", "xz", "iso"),
    "video": ("mp4", "mov", "mkv", "webm", "avi", "wmv", "m4v"),
    "audio": ("mp3", "wav", "flac", "ogg", "m4a", "aac", "opus"),
    "code": (
        "py",
        "ipynb",
        "js",
        "mjs",
        "ts",
        "tsx",
        "jsx",
        "vue",
        "svelte",
        "java",
        "kt",
        "c",
        "h",
        "cpp",
        "hpp",
        "cs",
        "go",
        "rs",
        "rb",
        "php",
        "html",
        "htm",
        "css",
        "scss",
        "json",
        "yaml",
        "yml",
        "toml",
        "xml",
        "sql",
        "sh",
        "ps1",
        "bat",
        "gradle",
    ),
    "design": ("psd", "ai", "fig", "sketch", "xd", "afdesign", "afphoto", "indd"),
    "executable": ("exe", "msi", "dll", "msix", "appx"),
    "font": ("ttf", "otf", "woff", "woff2"),
    "database": ("db", "sqlite", "sqlite3", "accdb"),
}
EXTENSION_CATEGORY: dict[str, str] = {ext: cat for cat, exts in _EXT.items() for ext in exts}

# Formats that are ZIP containers: a ZIP signature confirms them.
ZIP_FAMILY = frozenset(
    {
        "zip",
        "docx",
        "xlsx",
        "xlsm",
        "pptx",
        "odt",
        "ods",
        "odp",
        "epub",
        "jar",
        "apk",
        "xpi",
        "vsix",
        "msix",
        "appx",
        "fig",
        "sketch",
        "xd",
        "ipa",
        "nupkg",
        "kmz",
        "3mf",
    }
)
# Formats that are OLE2 compound files: an OLE signature confirms them.
OLE_FAMILY = frozenset({"doc", "xls", "ppt", "msi", "msg", "vsd", "pub"})


@dataclass(frozen=True, slots=True)
class Signature:
    name: str  # e.g. "png", "zip"
    category: str  # what this signature alone says the file is


def sniff(head: bytes) -> Signature | None:
    """Identify a file from its first bytes (16 are enough). None if unknown/text."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return Signature("png", "image")
    if head.startswith(b"\xff\xd8\xff"):
        return Signature("jpeg", "image")
    if head.startswith((b"GIF87a", b"GIF89a")):
        return Signature("gif", "image")
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return Signature("webp", "image")
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return Signature("wav", "audio")
    if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return Signature("avi", "video")
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return Signature("tiff", "image")
    if head.startswith(b"8BPS"):
        return Signature("psd", "design")
    if head.startswith(b"%PDF-"):
        return Signature("pdf", "pdf")
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        return Signature("zip", "archive")
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return Signature("ole", "document")
    if head.startswith(b"7z\xbc\xaf\x27\x1c"):
        return Signature("7z", "archive")
    if head.startswith(b"Rar!\x1a\x07"):
        return Signature("rar", "archive")
    if head.startswith(b"\x1f\x8b"):
        return Signature("gzip", "archive")
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"heic", b"heix", b"mif1", b"msf1", b"avif"):
            return Signature("heif", "image")
        if brand.startswith(b"M4A"):
            return Signature("m4a", "audio")
        return Signature("mp4", "video")
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return Signature("matroska", "video")
    if head.startswith((b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")):
        return Signature("mp3", "audio")
    if head.startswith(b"OggS"):
        return Signature("ogg", "audio")
    if head.startswith(b"fLaC"):
        return Signature("flac", "audio")
    if head.startswith(b"MZ"):
        return Signature("exe", "executable")
    if head.startswith(b"SQLite format 3\x00"):
        return Signature("sqlite", "database")
    if head.startswith((b"wOFF", b"wOF2")):
        return Signature("woff", "font")
    return None


@dataclass(frozen=True, slots=True)
class TypeVerdict:
    category: str
    extension: str  # lower case, no dot; "" if none
    signature: str | None  # what the bytes said, if anything
    confirmed: bool  # the bytes agree with the extension
    mismatch: bool  # the bytes contradict the extension (category taken from the bytes)


def _agrees(ext: str, sig: Signature) -> bool:
    if sig.name == "zip":
        return ext in ZIP_FAMILY
    if sig.name == "ole":
        return ext in OLE_FAMILY
    ext_cat = EXTENSION_CATEGORY.get(ext)
    if sig.name == "gzip":
        return ext in ("gz", "tgz")
    if sig.name in ("mp4", "m4a", "heif"):  # ISO media family shares one signature
        return ext_cat in ("video", "audio", "image") and (
            ext_cat == sig.category or ext in ("mp4", "m4v", "mov", "m4a", "heic", "heif", "avif")
        )
    return ext_cat == sig.category


def classify(extension: str, head: bytes | None) -> TypeVerdict:
    """Decide the type. ``head`` is None when the bytes could not or should not be read."""
    ext = extension.lower().lstrip(".")
    ext_cat = EXTENSION_CATEGORY.get(ext, "other")
    sig = sniff(head) if head else None
    if sig is None:
        return TypeVerdict(ext_cat, ext, None, False, False)
    if _agrees(ext, sig):
        return TypeVerdict(ext_cat, ext, sig.name, True, False)
    if ext not in EXTENSION_CATEGORY:
        # No extension, or one we don't know (e.g. ".winmd"): nothing to contradict,
        # so the bytes simply decide. "Mismatch" is reserved for a known extension
        # the bytes disagree with — a PDF named ".png".
        return TypeVerdict(sig.category, ext, sig.name, False, False)
    return TypeVerdict(sig.category, ext, sig.name, False, True)
