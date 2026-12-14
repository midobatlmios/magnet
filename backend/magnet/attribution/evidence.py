"""All evidence for one arriving file, grouped by project (spec §5.6). Pure.

``gather`` runs the five families of ``families.py`` and returns, for every project with
at least one item, all its items: the strongest per family is what scoring (M3.8) uses,
the rest stay for the explanation (M3.10: "items pointing elsewhere" included).
"""

from __future__ import annotations

from magnet.attribution import families
from magnet.attribution.types import AttributionInputs, Evidence, Family, strongest_per_family
from magnet.attribution.windows import VERSION as WINDOWS_VERSION
from magnet.attribution.windows import WindowResolver

VERSION = f"evidence-1+{families.VERSION}+{WINDOWS_VERSION}"

_ORDER = {f: i for i, f in enumerate(Family)}


def gather(
    inputs: AttributionInputs, resolver: WindowResolver | None = None
) -> dict[int, tuple[Evidence, ...]]:
    """Project id → its evidence, by family (O, D, S, L, F) and strongest first.

    Pass a ``resolver`` built for ``inputs.projects`` to reuse it across files.
    """
    resolver = resolver or WindowResolver(inputs.projects)
    spans = families.timeline(inputs.windows, inputs.as_of)
    found = [
        *families.origin_evidence(inputs),
        *families.direct_evidence(inputs, resolver, spans),
        *families.session_evidence(inputs, resolver, spans),
        *families.learned_evidence(inputs, spans),
        *families.focus_evidence(inputs),
    ]
    grouped: dict[int, list[Evidence]] = {}
    for e in found:
        grouped.setdefault(e.project_id, []).append(e)
    return {
        pid: tuple(sorted(items, key=lambda e: (_ORDER[e.family], -e.strength, e.reason)))
        for pid, items in sorted(grouped.items())
    }


strongest = strongest_per_family
