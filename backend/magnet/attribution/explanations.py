"""Explanations: a decision as stored data and as plain sentences (spec §5.6). Pure.

Every decision is stored with, for each candidate, its score and all its evidence (the
items that counted are marked), the checks and the engine version, so that it can
be explained years later without running the engine again.

Window titles are kept in their own field of each item, never in the reason text, so that
``redact_titles`` can clear them after the retention period (D2a) and the rest of the
explanation still reads well: "Code had it open when it arrived (atlas-web)".
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from magnet.attribution.types import (
    Candidate,
    Checks,
    Decision,
    Evidence,
    Family,
    Outcome,
    strongest_per_family,
)

FORMAT = 1


# ------------------------------------------------------------------ stored form


def _evidence(e: Evidence, counted: bool) -> dict[str, Any]:
    return {
        "family": e.family.value,
        "strength": e.strength,
        "reason": e.reason,
        "observed_at": e.observed_at,
        "window_title": e.window_title,
        "counted": counted,
    }


def _candidate(c: Candidate) -> dict[str, Any]:
    counted = {id(e) for e in strongest_per_family(c.evidence).values()}
    return {
        "project_id": c.project_id,
        "score": c.score,
        "evidence": [_evidence(e, id(e) in counted) for e in c.evidence],
    }


def to_json(decision: Decision) -> str:
    """The whole decision, as compact JSON with a fixed key order."""
    checks = decision.checks
    data = {
        "format": FORMAT,
        "outcome": decision.outcome.value,
        "engine_version": decision.engine_version,
        "context_as_of": decision.context_as_of,
        "learned_as_of": decision.learned_as_of,
        "project_id": decision.project_id,
        "checks": None
        if checks is None
        else {
            "strength": checks.strength,
            "margin": checks.margin,
            "not_ambient_only": checks.not_ambient_only,
            "no_contradiction": checks.no_contradiction,
            "about_the_file": checks.about_the_file,
        },
        "candidates": [_candidate(c) for c in decision.candidates],
    }
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def from_json(text: str) -> Decision:
    """The decision ``to_json`` stored (titles may since have been cleared)."""
    data = json.loads(text)
    if data.get("format") != FORMAT:
        raise ValueError(f"unknown explanation format {data.get('format')!r}")
    checks = data["checks"]
    return Decision(
        Outcome(data["outcome"]),
        data["engine_version"],
        data["context_as_of"],
        project_id=data["project_id"],
        candidates=tuple(
            Candidate(
                c["project_id"],
                c["score"],
                tuple(
                    Evidence(
                        c["project_id"],
                        Family(e["family"]),
                        e["strength"],
                        e["reason"],
                        observed_at=e["observed_at"],
                        window_title=e["window_title"],
                    )
                    for e in c["evidence"]
                ),
            )
            for c in data["candidates"]
        ),
        checks=None if checks is None else Checks(**checks),
        learned_as_of=data["learned_as_of"],
    )


def redact_titles(text: str) -> tuple[str, int]:
    """The same stored decision without window titles, and how many were cleared."""
    data = json.loads(text)
    cleared = 0
    for c in data.get("candidates", []):
        for e in c.get("evidence", []):
            if e.get("window_title") is not None:
                e["window_title"] = None
                cleared += 1
    if not cleared:
        return text, 0
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")), cleared


def has_titles(text: str) -> bool:
    data = json.loads(text)
    return any(
        e.get("window_title") is not None
        for c in data.get("candidates", [])
        for e in c.get("evidence", [])
    )


# ------------------------------------------------------------------ sentences

_FAILED = {
    "strength": "the evidence is too weak",
    "margin": "another project is too close",
    "not_ambient_only": "only recent activity points to it, and other projects were active too",
    "no_contradiction": "the file is inside another project's folder",
    "about_the_file": "only what was open at the time points to it, nothing about the file itself",
}


def _name(names: Mapping[int, str], pid: int) -> str:
    return names.get(pid, f"project #{pid}")


def _sentence(e: Evidence, titles: bool) -> str:
    text = e.reason[:1].upper() + e.reason[1:]
    if titles and e.window_title:
        text += f': "{e.window_title}"'
    return f"{text} ({e.family.value}, {e.strength:.2f})."


def explain(decision: Decision, names: Mapping[int, str], *, titles: bool = True) -> list[str]:
    """Plain sentences, most important first.

    "Assigned to Atlas (0.92). Code had it open when it arrived (direct, 0.85). ...
    Runner-up: Harbor (0.31)."
    """
    out: list[str] = []
    best = decision.candidates[0] if decision.candidates else None
    if decision.outcome is Outcome.EXCLUDED:
        return ["Not recorded with a project: it matched an exclusion."]
    if best is None:
        return ["No project found: nothing pointed to any project."]
    head = f"{_name(names, best.project_id)} ({best.score:.2f})"
    if decision.outcome is Outcome.AUTO:
        out.append(f"Assigned to {head}.")
    elif decision.outcome is Outcome.UNSURE:
        out.append(f"Not sure, best guess {head}.")
    else:
        out.append(f"No project found; the strongest hint was {head}.")
    counted = sorted(strongest_per_family(best.evidence).values(), key=lambda e: -e.strength)
    out += [_sentence(e, titles) for e in counted]
    if decision.checks is not None and decision.outcome is not Outcome.AUTO:
        failed = [text for field, text in _FAILED.items() if not getattr(decision.checks, field)]
        if failed:
            out.append("Left to you: " + "; ".join(failed) + ".")
    for other in decision.candidates[1:3]:
        out.append(f"Runner-up: {_name(names, other.project_id)} ({other.score:.2f}).")
    if len(decision.candidates) > 3:
        out.append(f"And {len(decision.candidates) - 3} more.")
    return out
