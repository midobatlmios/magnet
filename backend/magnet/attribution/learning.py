"""Learning from reviews (spec §5.6 "Learning from reviews"; architecture D5, D35). Pure.

Each review that says which project a file belongs to (or that it belongs to none)
teaches two kinds of association:

- **domain:** every host the file came from (download, referrer, page);
- **token:** every word of its name (at least 3 characters, not only digits, and not a
  word that programs put in every such name, like "screenshot").

Files answered together are **one** answer (as in the accuracy, D23): forty pictures given
to one project with one key are not forty witnesses. For each feature, a project's
**agreeing** count is the number of answers that gave it for a file with that feature;
its **disagreeing** count is the number that gave another project or "no project".
The order of the reviews does not matter. A word that turns up for many
projects ("final", "scan") so cancels itself out, while one that always means the same
project grows: 0.3 for one review more agreeing than disagreeing, rising towards the cap
of 0.8 (``families.learned_strength``).

Only the newest review of each file counts, skipped reviews teach nothing, and ``learn``
uses only reviews made **before** ``as_of``: replay must not learn from the future (D5).

The user can delete an association (settings page). From then on the reviews made before
do not count for that feature any more; later ones teach it again. A decision about a
file that arrived before the deletion still sees them, as it did at the time.

Window patterns are not learned: a pattern is a piece of a window title, and keeping it
would keep title text past the 30-day retention (D2).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from magnet.attribution.families import learned_strength
from magnet.attribution.types import LearnedAssociation, LearnedKind

VERSION = "learning-3"

# Written by the program that made or sent the file, whatever the file is about. Found on
# real answers: five WhatsApp pictures given to one project made "whatsapp" a sign of that
# project, strong enough to assign every later one by itself.
_SAID_BY_PROGRAMS = frozenset(
    {
        *("screenshot", "capture", "ecran", "écran"),
        *("image", "img", "photo", "vid", "dsc", "pxl", "mvimg"),
        # "WhatsApp Unknown 2026-12-21", "signal-2026-12-21", "received_1234"
        *("whatsapp", "ptt", "sticker", "unknown", "telegram", "signal", "messenger"),
        *("snapchat", "received", "chatgpt", "gemini", "dall"),
        *("untitled", "unnamed", "sans", "titre"),
        # the date in words, as ChatGPT writes it: "ChatGPT Image 21 déc. 2026"
        *("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"),
        *("janv", "févr", "mars", "avr", "mai", "juin", "juil", "août", "sept", "déc"),
    }
)

__all__ = ["VERSION", "Learned", "ReviewFact", "learn", "learned_strength", "token_features"]


@dataclass(frozen=True, slots=True)
class ReviewFact:
    """What one review said, and what the file looked like."""

    file_id: int
    reviewed_at: int
    project_id: int | None  # None: the file belongs to no project
    hosts: frozenset[str] = frozenset()
    tokens: frozenset[str] = frozenset()
    # Features the user deleted after this review, and when.
    forgotten: frozenset[tuple[LearnedKind, str, int]] = frozenset()

    def features(self, as_of: int) -> list[tuple[LearnedKind, str]]:
        """What this review still teaches at ``as_of``."""
        gone = {(kind, value) for kind, value, at in self.forgotten if at < as_of}
        found = [(LearnedKind.DOMAIN, h) for h in self.hosts]
        found += [(LearnedKind.TOKEN, t) for t in token_features(self.tokens)]
        return [f for f in found if f not in gone]


@dataclass(frozen=True, slots=True)
class Learned:
    associations: tuple[LearnedAssociation, ...]
    as_of: int | None  # the newest review used; None when none was


def token_features(tokens: Iterable[str]) -> frozenset[str]:
    """The words worth learning: none made only of digits (dates, counters), and none that
    says only which program made the file."""
    return frozenset(
        t for t in tokens if len(t) >= 3 and not t.isdigit() and t not in _SAID_BY_PROGRAMS
    )


def learn(facts: Iterable[ReviewFact], as_of: int) -> Learned:
    """Associations from the newest review of each file made before ``as_of``."""
    newest: dict[int, ReviewFact] = {}
    for f in facts:
        if f.reviewed_at >= as_of:
            continue
        kept = newest.get(f.file_id)
        if kept is None or f.reviewed_at >= kept.reviewed_at:
            newest[f.file_id] = f
    used = list(newest.values())
    # feature -> answers given for it: when, and a project id (None for "no project")
    answers: dict[tuple[LearnedKind, str], set[tuple[int, int | None]]] = {}
    for f in used:
        for feature in f.features(as_of):
            answers.setdefault(feature, set()).add((f.reviewed_at, f.project_id))
    associations: list[LearnedAssociation] = []
    for (kind, value), given in sorted(answers.items(), key=lambda a: a[0]):
        said = [pid for _at, pid in given]
        for pid in sorted({p for p in said if p is not None}):
            agree = said.count(pid)
            disagree = len(said) - agree
            if learned_strength(agree, disagree) > 0:
                associations.append(LearnedAssociation(kind, value, pid, agree, disagree))
    newest_review = max((f.reviewed_at for f in used), default=None)
    return Learned(tuple(associations), newest_review)
