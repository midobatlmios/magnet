"""Pure attribution engine: ``AttributionInputs`` in, ``Decision`` out.

MUST NOT import Windows APIs, the database, the disk or the clock (docs/architecture.md
§2; enforced by import-linter, see pyproject.toml).
"""

from magnet.attribution.types import (
    Alias,
    ArrivingFile,
    AttributionEngine,
    AttributionInputs,
    AttributionSettings,
    Candidate,
    Checks,
    Decision,
    Evidence,
    Family,
    FileActivity,
    Focus,
    LearnedAssociation,
    LearnedKind,
    Origin,
    Outcome,
    Project,
)

__all__ = [
    "Alias",
    "ArrivingFile",
    "AttributionEngine",
    "AttributionInputs",
    "AttributionSettings",
    "Candidate",
    "Checks",
    "Decision",
    "Evidence",
    "Family",
    "FileActivity",
    "Focus",
    "LearnedAssociation",
    "LearnedKind",
    "Origin",
    "Outcome",
    "Project",
]
