"""M3.12: learned associations from reviews."""

from __future__ import annotations

import random
from collections.abc import Iterable

from hypothesis import given
from hypothesis import strategies as st
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from magnet.attribution import (
    ArrivingFile,
    AttributionInputs,
    LearnedAssociation,
    LearnedKind,
    Outcome,
    Project,
)
from magnet.attribution.decision import MagnetEngine
from magnet.attribution.families import name_tokens
from magnet.attribution.learning import ReviewFact, learn, token_features
from magnet.core.observations import OriginSource
from magnet.database.models import (
    FileOriginRow,
    FileRow,
    ProjectMergeRow,
    ProjectRow,
    ReviewVerdict,
    ReviewVia,
)
from magnet.database.repositories import attributions
from magnet.engine.decisions import store
from magnet.engine.learned import forget, forgotten, load_facts

T = 1_000_000_000


def fact(
    file_id: int, at: int, pid: int | None, *, hosts: Iterable[str] = (), tokens: Iterable[str] = ()
) -> ReviewFact:
    return ReviewFact(file_id, at, pid, frozenset(hosts), frozenset(tokens))


def found(facts: list[ReviewFact], as_of: int = T) -> set[tuple[LearnedKind, str, int, int, int]]:
    return {
        (a.kind, a.value, a.project_id, a.agree, a.disagree)
        for a in learn(facts, as_of).associations
    }


def test_one_review_teaches_its_hosts_and_name_words() -> None:
    facts = [fact(1, 1, 7, hosts={"docs.example"}, tokens={"invoice", "atlas", "2026", "v2"})]
    assert found(facts) == {
        (LearnedKind.DOMAIN, "docs.example", 7, 1, 0),
        (LearnedKind.TOKEN, "invoice", 7, 1, 0),
        (LearnedKind.TOKEN, "atlas", 7, 1, 0),
    }  # "2026" (digits) and "v2" (short) are not learned


def test_words_used_for_several_projects_cancel_out() -> None:
    facts = [
        fact(1, 1, 7, tokens={"final", "atlas"}),
        fact(2, 2, 8, tokens={"final"}),
        fact(3, 3, 7, tokens={"atlas"}),
    ]
    got = found(facts)
    assert (LearnedKind.TOKEN, "atlas", 7, 2, 0) in got
    assert not any(value == "final" for _k, value, *_rest in got)  # 1 against 1 for both


def test_no_project_reviews_count_against() -> None:
    facts = [
        fact(1, 1, 7, tokens={"scan"}),
        fact(2, 2, None, tokens={"scan"}),
        fact(3, 3, 7, tokens={"scan"}),
    ]
    assert found(facts) == {(LearnedKind.TOKEN, "scan", 7, 2, 1)}


def test_only_the_newest_review_of_a_file_counts() -> None:
    facts = [fact(1, 1, 7, tokens={"atlas"}), fact(1, 5, 8, tokens={"atlas"})]
    assert found(facts) == {(LearnedKind.TOKEN, "atlas", 8, 1, 0)}


def test_reviews_from_the_arrival_on_are_not_used() -> None:
    facts = [fact(1, 10, 7, tokens={"atlas"}), fact(2, 20, 7, tokens={"atlas"})]
    early = learn(facts, as_of=20)
    assert [(a.agree, early.as_of) for a in early.associations] == [(1, 10)]
    assert learn(facts, as_of=10) == learn([], as_of=10)
    assert learn([], as_of=10).as_of is None
    # A later review that changed the answer is not seen before it was made.
    changed = [fact(1, 10, 7, tokens={"atlas"}), fact(1, 30, 8, tokens={"atlas"})]
    assert found(changed, as_of=20) == {(LearnedKind.TOKEN, "atlas", 7, 1, 0)}


reviews = st.lists(
    st.builds(
        fact,
        st.integers(1, 6),
        st.integers(0, 50),
        st.one_of(st.none(), st.integers(1, 3)),
        tokens=st.sets(st.sampled_from(["atlas", "final", "scan", "harbor"]), max_size=3),
    ),
    max_size=15,
)


@given(reviews, st.randoms(use_true_random=False))
def test_the_order_of_reviews_does_not_matter(facts: list[ReviewFact], rnd: random.Random) -> None:
    # Two reviews of one file at the same moment are a tie; keep times unique per file.
    unique = list({(f.file_id, f.reviewed_at): f for f in facts}.values())
    shuffled = unique[:]
    rnd.shuffle(shuffled)
    assert learn(unique, 100) == learn(shuffled, 100)


@given(reviews)
def test_learned_strength_never_passes_the_cap(facts: list[ReviewFact]) -> None:
    from magnet.attribution.families import learned_strength

    for a in learn(facts, 100).associations:
        assert 0 < learned_strength(a.agree, a.disagree) <= 0.8
        assert a.agree > a.disagree


def test_a_learned_word_helps_the_engine() -> None:
    atlas = Project(1, "Atlas", (r"C:\Users\sam\Desktop\atlas-web",))
    learned = learn(
        [fact(9, T - 100, 1, tokens={"rivers"}), fact(8, T - 50, 1, tokens={"rivers"})], T
    )
    inputs = AttributionInputs(
        ArrivingFile(r"C:\Users\sam\Downloads\rivers-2026.geojson", T),
        (atlas,),
        learned=learned.associations,
        learned_as_of=learned.as_of,
    )
    d = MagnetEngine().decide(inputs)
    assert d.outcome is Outcome.UNSURE  # 0.55 alone: a hint, not enough to decide
    assert d.candidates[0].project_id == 1
    assert d.learned_as_of == T - 50
    assert learned.associations == (LearnedAssociation(LearnedKind.TOKEN, "rivers", 1, 2, 0),)


# ------------------------------------------------------------------ from the database


def test_load_facts_reads_what_each_review_says(engine: Engine) -> None:
    with Session(engine) as s, s.begin():
        a, b, c = (ProjectRow(name=n, created_at=1, updated_at=1) for n in ("A", "B", "C"))
        s.add_all([a, b, c])
        s.flush()
        s.add(ProjectMergeRow(project_id=c.id, into_id=a.id, merged_at=1))
        files = []
        for n in range(4):
            f = FileRow(
                original_name=f"Atlas-report {n}.pdf",
                current_path=rf"C:\D\{n}.pdf",
                path_key=rf"c:\d\{n}.pdf",
                first_seen_at=T,
                last_seen_at=T,
            )
            s.add(f)
            s.flush()
            files.append(f.id)
        s.add(
            FileOriginRow(
                file_id=files[0],
                source=OriginSource.ZONE_IDENTIFIER,
                host_url="https://www.docs.example/x.pdf",
            )
        )
        empty = MagnetEngine().decide(AttributionInputs(ArrivingFile(r"C:\D\x.pdf", T), ()))
        ids = [store(s, f, empty, T) for f in files]
        attributions.review(s, ids[0], ReviewVerdict.INCORRECT, b.id, ReviewVia.INBOX, T + 1)
        attributions.review(s, ids[1], ReviewVerdict.CORRECT, None, ReviewVia.INBOX, T + 2)
        attributions.review(s, ids[2], ReviewVerdict.SKIPPED, None, ReviewVia.INBOX, T + 3)
        attributions.review(s, ids[3], ReviewVerdict.INCORRECT, c.id, ReviewVia.SEARCH, T + 4)
        bid, aid = b.id, a.id
    with Session(engine) as s:
        facts = load_facts(s)
    assert [(f.file_id, f.project_id) for f in facts] == [
        (files[0], bid),
        (files[1], None),  # "correct" for an inbox file: no project
        (files[3], aid),  # C was merged into A
    ]  # the skipped review teaches nothing
    assert facts[0].hosts == {"docs.example"}
    assert facts[0].tokens == {"atlas", "report"}


def test_a_deleted_association_stays_away_until_new_answers_teach_it(engine: Engine) -> None:
    def answer(session: Session, n: int, at: int) -> None:
        f = FileRow(
            original_name=f"harbor {n}.pdf",
            current_path=rf"C:\D\harbor {n}.pdf",
            path_key=rf"c:\d\harbor {n}.pdf",
            first_seen_at=T,
            last_seen_at=T,
        )
        session.add(f)
        session.flush()
        decided = store(
            session,
            f.id,
            MagnetEngine().decide(AttributionInputs(ArrivingFile(f.current_path, T), ())),
            T,
        )
        attributions.review(session, decided, ReviewVerdict.INCORRECT, 1, ReviewVia.INBOX, at)

    def words(session: Session, as_of: int) -> list[tuple[str, int]]:
        return [(a.value, a.agree) for a in learn(load_facts(session), as_of).associations]

    with Session(engine) as s:
        s.add(ProjectRow(name="Harbor", created_at=1, updated_at=1))
        s.flush()
        answer(s, 1, T + 10)
        answer(s, 2, T + 20)
        assert words(s, T + 100) == [("harbor", 2)]
        forget(s, LearnedKind.TOKEN, "harbor", T + 30)
        assert words(s, T + 100) == []
        assert words(s, T + 25) == [("harbor", 2)]  # decided before the deletion: as it was
        answer(s, 3, T + 40)
        assert words(s, T + 100) == [("harbor", 1)]  # only what was said since
        forget(s, LearnedKind.TOKEN, "harbor", T + 50)
        assert words(s, T + 100) == []
        assert forgotten(s) == {(LearnedKind.TOKEN, "harbor"): T + 50}


def test_load_facts_on_an_old_database(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP TABLE reviews")
    with Session(engine) as s:
        assert load_facts(s) == []


# ------------------------------------------------------------------ groups and places


def test_files_answered_together_are_one_answer() -> None:
    together = [fact(n, 5, 7, tokens={"brochure"}) for n in range(40)]
    assert found(together) == {(LearnedKind.TOKEN, "brochure", 7, 1, 0)}
    # One later answer against it takes the hint away again.
    assert found([*together, fact(99, 6, None, tokens={"brochure"})]) == set()


def test_names_that_an_app_gives_teach_nothing() -> None:
    """One wrong lesson assigned every later WhatsApp picture to one project (GATE M3)."""
    names = (
        "WhatsApp Image 2026-12-21 at 11.19.03.jpeg",
        "WhatsApp Unknown 2026-12-21 at 13.20.14.zip",
        "ChatGPT Image 21 déc. 2026, 10_11_12.png",
        "ChatGPT Image Dec 21, 2026, 10_11_12 AM.png",
        "signal-2026-12-21-101112.jpeg",
        "Capture d'écran 2026-12-21 101112.png",
        "VID_20261221_101112.mp4",
        "received_1234567890.jpeg",
    )
    for name in names:
        assert token_features(name_tokens(name)) == frozenset(), name
    assert token_features(name_tokens("WhatsApp Image résistance maroc.jpeg")) == {
        "résistance",
        "maroc",
    }


def test_words_written_by_programs_teach_nothing() -> None:
    names = {"screenshot", "capture", "écran", "image", "img", "photo"}
    assert found([fact(1, 1, 7, tokens=names | {"lesson"})]) == {
        (LearnedKind.TOKEN, "lesson", 7, 1, 0)
    }
