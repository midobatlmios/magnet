"""M3.7: evidence families O, D, S, L, F."""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from magnet.attribution import (
    Alias,
    ArrivingFile,
    AttributionInputs,
    Evidence,
    Family,
    FileActivity,
    Focus,
    LearnedAssociation,
    LearnedKind,
    Origin,
    Project,
)
from magnet.attribution.evidence import gather, strongest
from magnet.attribution.families import (
    FOCUS,
    INSIDE_PROJECT,
    NEAR_FACTOR,
    SESSION_MAX,
    URL_DOMAIN,
    URL_REPOSITORY,
    Span,
    in_front_at,
    learned_strength,
    timeline,
)
from magnet.attribution.windows import IDE_FOLDER
from magnet.core.observations import AliasKind, ContextEvent, OriginSource, WindowObservation

ATLAS = Project(
    1,
    "Atlas",
    (r"C:\Users\sam\Desktop\atlas-web",),
    (
        Alias(AliasKind.REMOTE_URL, "https://github.com/sam-dev/atlas-web"),
        Alias(AliasKind.DOMAIN, "atlasbikes.example"),
    ),
)
ECOLE = Project(2, "École", (r"C:\Users\sam\Desktop\École Projet",), ())
NESTED = Project(3, "Atlas API", (r"C:\Users\sam\Desktop\atlas-web\api",), ())
PROJECTS = (ATLAS, ECOLE, NESTED)

T = 1_000_000_000  # arrival
MIN = 60_000
DOWNLOADS = r"C:\Users\sam\Downloads"
CODE_ATLAS = ("Code.exe", "app.py - atlas-web - Visual Studio Code")
CODE_ECOLE = ("Code.exe", "notes.md - École Projet - Visual Studio Code")
FIREFOX = ("firefox.exe", "Weather today — Mozilla Firefox")


def w(
    ts: int, app: tuple[str, str] | None = None, event: ContextEvent | None = None
) -> WindowObservation:
    if app is None:
        return WindowObservation(ts=ts, event=event or ContextEvent.LOCK)
    return WindowObservation(
        ts=ts, event=event or ContextEvent.FOREGROUND, process_name=app[0], window_title=app[1]
    )


def inputs(
    path: str = DOWNLOADS + r"\report.pdf",
    *,
    windows: tuple[WindowObservation, ...] = (),
    origins: tuple[Origin, ...] = (),
    activity: tuple[FileActivity, ...] = (),
    learned: tuple[LearnedAssociation, ...] = (),
    focus: Focus | None = None,
    live: bool = True,
    as_of: int | None = None,
) -> AttributionInputs:
    return AttributionInputs(
        file=ArrivingFile(path=path, arrived_at=T, live=live, origins=origins),
        projects=PROJECTS,
        windows=windows,
        file_activity=activity,
        learned=learned,
        learned_as_of=T if learned else None,
        focus=focus,
        context_as_of=as_of,
    )


def items(i: AttributionInputs, family: Family) -> list[tuple[int, float]]:
    return [
        (e.project_id, e.strength)
        for found in gather(i).values()
        for e in found
        if e.family is family
    ]


def download(
    *, host_url: str | None = None, referrer_url: str | None = None, tab_url: str | None = None
) -> tuple[Origin, ...]:
    return (Origin(OriginSource.ZONE_IDENTIFIER, host_url, referrer_url, tab_url),)


# ------------------------------------------------------------------ O


def test_saved_inside_a_project_folder_is_decisive() -> None:
    assert items(inputs(r"C:\Users\sam\Desktop\atlas-web\docs\a.txt"), Family.ORIGIN) == [
        (1, INSIDE_PROJECT)
    ]


def test_the_most_specific_project_folder_wins() -> None:
    assert items(inputs(r"C:\Users\sam\Desktop\atlas-web\api\b.py"), Family.ORIGIN) == [
        (3, INSIDE_PROJECT)
    ]


def test_folders_ignore_case_and_accents_as_windows_does() -> None:
    assert items(inputs(r"c:\users\SAM\desktop\ÉCOLE PROJET\x.docx"), Family.ORIGIN) == [
        (2, INSIDE_PROJECT)
    ]


def test_a_look_alike_folder_is_not_inside() -> None:
    assert items(inputs(r"C:\Users\sam\Desktop\atlas-web-fork\a.txt"), Family.ORIGIN) == []


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/Sam-Dev/atlas-web/archive/refs/heads/main.zip",
        "https://codeload.github.com/sam-dev/atlas-web/zip/refs/heads/main",
        "https://raw.githubusercontent.com/sam-dev/atlas-web/main/logo.svg",
        "https://github.com/sam-dev/atlas-web.git",
    ],
)
def test_an_address_on_the_projects_repository(url: str) -> None:
    assert items(inputs(origins=download(host_url=url)), Family.ORIGIN) == [(1, URL_REPOSITORY)]


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/sam-dev/atlas-web-fork/archive/main.zip",
        "https://github.com/sam-dev",
        "https://gitlab.com/sam-dev/atlas-web/main.zip",
        "http://[::1",  # broken address
        "",
    ],
)
def test_other_addresses_are_not_the_repository(url: str) -> None:
    assert items(inputs(origins=download(host_url=url)), Family.ORIGIN) == []


def test_an_address_on_the_projects_domain() -> None:
    for url in ("https://shop.atlasbikes.example/p/1", "http://www.atlasbikes.example"):
        assert items(inputs(origins=download(referrer_url=url)), Family.ORIGIN) == [(1, URL_DOMAIN)]
    assert (
        items(inputs(origins=download(tab_url="https://notatlasbikes.example")), Family.ORIGIN)
        == []
    )


def test_origin_reasons_name_the_alias_not_the_whole_address() -> None:
    url = "https://github.com/sam-dev/atlas-web/releases/download/v1/x.zip?token=abc"
    (e,) = gather(inputs(origins=download(host_url=url)))[1]
    assert e.reason == "download address is on its repository github.com/sam-dev/atlas-web"


# ------------------------------------------------------------------ D


def test_the_window_in_front_at_arrival() -> None:
    i = inputs(windows=(w(T - 2 * MIN, FIREFOX), w(T - 10_000, CODE_ATLAS)))
    d = [e for e in gather(i)[1] if e.family is Family.DIRECT]
    assert [(e.strength, e.observed_at, e.window_title) for e in d] == [
        (IDE_FOLDER, T - 10_000, CODE_ATLAS[1])
    ]
    assert CODE_ATLAS[1] not in d[0].reason
    assert d[0].reason == "Code had it open when it arrived (atlas-web)"


def test_a_window_just_before_the_arrival_counts_less() -> None:
    i = inputs(windows=(w(T - 20_000, CODE_ATLAS), w(T - 5_000, FIREFOX)))
    assert items(i, Family.DIRECT) == [(1, IDE_FOLDER * NEAR_FACTOR)]


def test_a_window_longer_ago_than_the_direct_window_is_not_direct() -> None:
    i = inputs(windows=(w(T - 60_000, CODE_ATLAS), w(T - 35_000, FIREFOX)))
    assert items(i, Family.DIRECT) == []
    assert [pid for pid, _s in items(i, Family.SESSION)] == [1]


def test_a_window_just_after_the_arrival_counts_when_it_may_be_seen() -> None:
    later = (w(T - MIN, FIREFOX), w(T + 10_000, CODE_ATLAS))
    assert items(inputs(windows=later, as_of=T + 20_000), Family.DIRECT) == [
        (1, IDE_FOLDER * NEAR_FACTOR)
    ]
    assert items(inputs(windows=later[:1], as_of=T), Family.DIRECT) == []


def test_the_same_window_polled_again_is_one_item() -> None:
    i = inputs(
        windows=(
            w(T - 25_000, CODE_ATLAS),
            w(T - 20_000, CODE_ATLAS, ContextEvent.POLL),
            w(T - 15_000, CODE_ATLAS, ContextEvent.POLL),
        )
    )
    assert items(i, Family.DIRECT) == [(1, IDE_FOLDER)]


def test_nothing_is_in_front_while_locked() -> None:
    i = inputs(windows=(w(T - 5 * MIN, CODE_ATLAS), w(T - 2 * MIN, None, ContextEvent.LOCK)))
    assert items(i, Family.DIRECT) == []


def test_a_screenshot_counts_its_own_window_in_full() -> None:
    shot = Origin(OriginSource.SCREENSHOT, window=w(T - 3 * MIN, CODE_ECOLE))
    assert items(inputs(origins=(shot,)), Family.DIRECT) == [(2, IDE_FOLDER)]


# ------------------------------------------------------------------ S


def test_a_full_session_in_one_project() -> None:
    i = inputs(windows=(w(T - 20 * MIN, CODE_ATLAS),))
    ((pid, strength),) = items(i, Family.SESSION)
    assert pid == 1
    assert strength == pytest.approx(SESSION_MAX * IDE_FOLDER)
    (e,) = [e for e in gather(i)[1] if e.family is Family.SESSION]
    assert e.reason == "in front for 15 minutes of the last 15 minutes, mostly Code"


def test_recent_work_weighs_more_than_older_work() -> None:
    recent = inputs(windows=(w(T - 15 * MIN, FIREFOX), w(T - 5 * MIN, CODE_ATLAS)))
    older = inputs(
        windows=(w(T - 15 * MIN, CODE_ATLAS), w(T - 10 * MIN, FIREFOX)),
    )
    assert items(recent, Family.SESSION)[0][1] > 2 * items(older, Family.SESSION)[0][1]


def test_idle_time_is_not_work() -> None:
    busy = inputs(windows=(w(T - 10 * MIN, CODE_ATLAS),))
    idle = inputs(
        windows=(
            w(T - 10 * MIN, CODE_ATLAS),
            w(T - 8 * MIN, None, ContextEvent.IDLE_START),
            w(T - MIN, None, ContextEvent.IDLE_END),
        )
    )
    assert items(idle, Family.SESSION)[0][1] < items(busy, Family.SESSION)[0][1]


def test_two_projects_both_get_session_evidence() -> None:
    i = inputs(windows=(w(T - 10 * MIN, CODE_ECOLE), w(T - 4 * MIN, CODE_ATLAS)))
    assert sorted(pid for pid, _s in items(i, Family.SESSION)) == [1, 2]


def test_file_changes_in_a_project_folder() -> None:
    edit = r"C:\Users\sam\Desktop\atlas-web\app.py"
    now = tuple(FileActivity(T - k * 1000, edit) for k in (4, 3, 2, 1))
    assert items(inputs(activity=now), Family.SESSION) == [
        (1, pytest.approx(SESSION_MAX, rel=0.01))
    ]
    old = (FileActivity(T - 10 * MIN, edit),)
    assert items(inputs(activity=old), Family.SESSION) == [
        (1, pytest.approx(SESSION_MAX * 0.25 / 4))
    ]
    api = (FileActivity(T - MIN, r"C:\Users\sam\Desktop\atlas-web\api\routes.py"),)
    assert [pid for pid, _s in items(inputs(activity=api), Family.SESSION)] == [3]


def test_changes_after_the_arrival_are_not_recent_work() -> None:
    later = (FileActivity(T + 5_000, r"C:\Users\sam\Desktop\atlas-web\app.py"),)
    assert items(inputs(activity=later, as_of=T + 10_000), Family.SESSION) == []


@settings(max_examples=60, deadline=None)
@given(
    st.lists(
        st.tuples(
            st.integers(1, 3 * MIN), st.sampled_from([CODE_ATLAS, CODE_ECOLE, FIREFOX, None])
        ),
        max_size=12,
    )
)
def test_session_strength_stays_between_0_and_the_cap(
    steps: list[tuple[int, tuple[str, str] | None]],
) -> None:
    ts, records = T - 20 * MIN, []
    for gap, app in steps:
        ts = min(T, ts + gap)
        records.append(w(ts, app, None if app else ContextEvent.IDLE_START))
    for _pid, strength in items(inputs(windows=tuple(records)), Family.SESSION):
        assert 0 <= strength <= SESSION_MAX


# ------------------------------------------------------------------ L


def test_learned_strength_rises_with_agreeing_reviews_up_to_the_cap() -> None:
    assert learned_strength(1, 0) == pytest.approx(0.30)
    assert learned_strength(2, 0) == pytest.approx(0.55)
    assert learned_strength(3, 1) == pytest.approx(0.55)
    assert learned_strength(1, 1) == 0
    assert learned_strength(0, 4) == 0
    values = [learned_strength(n, 0) for n in range(1, 60)]
    assert values == sorted(values)
    assert values[-1] <= 0.80


def test_learned_word_in_the_file_name() -> None:
    i = inputs(
        DOWNLOADS + r"\Atlas-invoice_2026.pdf",
        learned=(
            LearnedAssociation(LearnedKind.TOKEN, "atlas", 1, agree=2),
            LearnedAssociation(LearnedKind.TOKEN, "voice", 2, agree=5),  # part of a word
        ),
    )
    assert items(i, Family.LEARNED) == [(1, pytest.approx(0.55))]


def test_learned_domain_and_window_phrase() -> None:
    mail = ("thunderbird.exe", "Quote for the Atlas frame - Inbox")
    i = inputs(
        origins=download(host_url="https://cdn.framesupplier.example/q.pdf"),
        windows=(w(T - MIN, mail),),
        learned=(
            LearnedAssociation(LearnedKind.DOMAIN, "framesupplier.example", 1, agree=1),
            LearnedAssociation(LearnedKind.WINDOW_PATTERN, "atlas frame", 2, agree=1),
        ),
    )
    found = gather(i)
    (dom,) = [e for e in found[1] if e.family is Family.LEARNED]
    (pat,) = [e for e in found[2] if e.family is Family.LEARNED]
    assert dom.reason == "its address is on framesupplier.example, linked to it by 1 review"
    assert pat.window_title == mail[1]
    assert mail[1] not in pat.reason


def test_learned_items_that_do_not_count() -> None:
    i = inputs(
        DOWNLOADS + r"\atlas.pdf",
        learned=(
            LearnedAssociation(LearnedKind.TOKEN, "atlas", 99, agree=3),  # not a project
            LearnedAssociation(LearnedKind.TOKEN, "atlas", 2, agree=1, disagree=1),
        ),
    )
    assert items(i, Family.LEARNED) == []


# ------------------------------------------------------------------ F


def test_focus() -> None:
    assert items(inputs(focus=Focus(2, T - MIN)), Family.FOCUS) == [(2, FOCUS)]
    assert items(inputs(focus=Focus(99, T - MIN)), Family.FOCUS) == []


# ------------------------------------------------------------------ files found later


def test_a_file_found_by_a_rescan_has_no_context_evidence() -> None:
    i = inputs(
        r"C:\Users\sam\Desktop\atlas-web\found.txt",
        windows=(w(T - 10 * MIN, CODE_ECOLE),),
        activity=(FileActivity(T - MIN, r"C:\Users\sam\Desktop\École Projet\a.md"),),
        learned=(LearnedAssociation(LearnedKind.TOKEN, "found", 2, agree=1),),
        focus=Focus(2, T - MIN),
        live=False,
    )
    families = {e.family for found in gather(i).values() for e in found}
    assert families == {Family.ORIGIN, Family.LEARNED}


# ------------------------------------------------------------------ together


def test_everything_together_grouped_ordered_and_repeatable() -> None:
    i = inputs(
        origins=download(host_url="https://github.com/sam-dev/atlas-web/archive/main.zip"),
        windows=(w(T - 12 * MIN, CODE_ECOLE), w(T - 6 * MIN, CODE_ATLAS)),
        activity=(FileActivity(T - 2 * MIN, r"C:\Users\sam\Desktop\atlas-web\app.py"),),
        focus=Focus(1, T - 30 * MIN),
    )
    found = gather(i)
    assert found == gather(i)
    assert list(found) == [1, 2]
    assert [e.family for e in found[1]] == [
        Family.ORIGIN,
        Family.DIRECT,
        Family.SESSION,
        Family.SESSION,
        Family.FOCUS,
    ]
    best = strongest(found[1])
    assert best[Family.SESSION].strength == max(
        e.strength for e in found[1] if e.family is Family.SESSION
    )
    titles = {CODE_ATLAS[1], CODE_ECOLE[1]}
    for e in (e for es in found.values() for e in es):
        assert isinstance(e, Evidence)
        assert not any(t in e.reason for t in titles)


def test_timeline_resumes_after_unlock_and_forgets_after_engine_start() -> None:
    spans = timeline(
        (
            w(0, CODE_ATLAS),
            w(10, None, ContextEvent.LOCK),
            w(20, None, ContextEvent.UNLOCK),
            w(30, None, ContextEvent.ENGINE_START),
            w(40, FIREFOX),
        ),
        50,
    )
    assert [(s.start, s.end, s.window.process_name) for s in spans] == [
        (0, 10, "Code.exe"),
        (20, 30, "Code.exe"),
        (40, 50, "firefox.exe"),
    ]
    assert in_front_at(spans, 10) == Span(0, 10, spans[0].window)
    assert in_front_at(spans, 15) is None


@pytest.mark.parametrize("block", [ContextEvent.PAUSED, ContextEvent.SUSPEND])
def test_the_window_before_a_pause_or_sleep_is_forgotten(block: ContextEvent) -> None:
    lift = {ContextEvent.PAUSED: ContextEvent.UNPAUSED, ContextEvent.SUSPEND: ContextEvent.RESUME}
    i = inputs(
        windows=(
            w(T - 14 * MIN, CODE_ATLAS),
            w(T - 13 * MIN, None, block),
            w(T - 2000, None, lift[block]),
        )
    )
    assert items(i, Family.DIRECT) == []
