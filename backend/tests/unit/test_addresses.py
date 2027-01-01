"""Which texts name a web site (D64)."""

from __future__ import annotations

import pytest

from magnet.attribution import Origin
from magnet.attribution.families import hosts
from magnet.core.addresses import web_address
from magnet.core.observations import OriginSource


@pytest.mark.parametrize(
    ("text", "host"),
    [
        ("https://www.Example.com/a?b=c", "www.example.com"),
        ("docs.example.com/page", "docs.example.com"),
        ("localhost:3000/login", "localhost"),
        ("  ftp://files.example.com/x ", "files.example.com"),
        ("about:internet", None),
        ("About:Blank", None),
        ("mailto:me@example.com", None),
        ("blob:https://example.com/123", None),
        ("data:image/png;base64,AAAA", None),
        ("file:///C:/a.txt", None),
        ("http://[", None),
        ("", None),
        (None, None),
    ],
)
def test_the_site_of_an_address(text: str | None, host: str | None) -> None:
    found = web_address(text)
    assert (found.hostname if found else None) == host


def test_an_unknown_address_teaches_nothing() -> None:
    unknown = Origin(OriginSource.ZONE_IDENTIFIER, host_url="about:internet")
    assert hosts((unknown,)) == set()
