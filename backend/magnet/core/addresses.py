"""Web addresses as browsers and Windows note them for a download. Pure."""

from __future__ import annotations

import re
from urllib.parse import SplitResult, urlsplit

# "about:internet", "mailto:me@example.com", "blob:https://…", but not "localhost:3000".
_NAMES_NO_SITE = re.compile(r"[a-z][a-z0-9+.-]*:(?!//|\d)", re.IGNORECASE)


def web_address(url: str | None) -> SplitResult | None:
    """``url`` taken apart, with or without ``https://`` in front; None if it names no site.

    ``about:internet`` is noted for a download whose address is not known. Read as a site
    called "about", it linked every such download to one project (D64).
    """
    text = (url or "").strip()
    if not text or _NAMES_NO_SITE.match(text):
        return None
    try:
        split = urlsplit(text if "//" in text else f"https://{text}")
        return split if split.hostname else None
    except ValueError:
        return None
