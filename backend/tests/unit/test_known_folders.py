"""M1.8: watched-folder resolution, incl. simulated OneDrive redirection and Unicode."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pytest

from magnet.collectors.known_folders import (
    KNOWN_FOLDER_IDS,
    WatchedFolder,
    folder_for,
    is_within,
    resolve_watched_folders,
    watch_roots,
)
from magnet.core.config import load_settings
from magnet.core.errors import ConfigError


@dataclass
class FakeFolderApi:
    paths: dict[str, Path] = field(default_factory=dict)  # name -> path
    calls: list[str] = field(default_factory=list)

    def known_folder_path(self, folder_id: str) -> str | None:
        self.calls.append(folder_id)
        for name, fid in KNOWN_FOLDER_IDS.items():
            if fid == folder_id and name in self.paths:
                return str(self.paths[name])
        return None


def make(base: Path, *parts: str) -> Path:
    p = base.joinpath(*parts)
    p.mkdir(parents=True)
    return p


@pytest.fixture
def plain(tmp_path: Path) -> FakeFolderApi:
    home = tmp_path / "Users" / "PC"
    return FakeFolderApi(
        {
            "desktop": make(home, "Desktop"),
            "downloads": make(home, "Downloads"),
            "pictures": make(home, "Pictures"),
            "screenshots": make(home, "Pictures", "Screenshots"),
        }
    )


def by_name(folders: list[WatchedFolder]) -> dict[str, WatchedFolder]:
    return {f.name: f for f in folders}


def test_resolves_all_four_through_the_api(plain: FakeFolderApi) -> None:
    folders = resolve_watched_folders(plain)
    assert [f.name for f in folders] == ["desktop", "downloads", "pictures", "screenshots"]
    assert all(f.source == "known" and f.exists for f in folders)
    assert len(plain.calls) == 4  # asked Windows, nothing guessed


def test_onedrive_redirection_followed(tmp_path: Path) -> None:
    """OneDrive 'back up Desktop/Pictures' moves them; we must use where Windows says."""
    onedrive = tmp_path / "Users" / "PC" / "OneDrive"
    api = FakeFolderApi(
        {
            "desktop": make(onedrive, "Desktop"),
            "downloads": make(tmp_path, "Users", "PC", "Downloads"),  # not redirected
            "pictures": make(onedrive, "Pictures"),
            "screenshots": make(onedrive, "Pictures", "Screenshots"),
        }
    )
    folders = by_name(resolve_watched_folders(api))
    assert folders["desktop"].path == onedrive / "Desktop"
    assert folders["pictures"].path == onedrive / "Pictures"
    assert is_within(folders["screenshots"].path, folders["pictures"].path)


def test_unicode_paths(tmp_path: Path) -> None:
    base = make(tmp_path, "Utilisateurs", "Élodie", "Bureau – Résistances")  # noqa: RUF001
    api = FakeFolderApi({"desktop": base})
    [f] = resolve_watched_folders(api, known=["desktop"])
    assert f.path == base and f.exists


def test_missing_folder_reported_not_dropped(tmp_path: Path) -> None:
    api = FakeFolderApi({"screenshots": tmp_path / "Pictures" / "Screenshots"})  # not created
    [f] = resolve_watched_folders(api, known=["screenshots"])
    assert f.exists is False
    assert watch_roots([f]) == []  # nothing to watch until it exists


def test_unresolvable_folder_skipped(tmp_path: Path) -> None:
    api = FakeFolderApi({"desktop": make(tmp_path, "Desktop")})
    folders = resolve_watched_folders(api)
    assert [f.name for f in folders] == ["desktop"]


def test_extra_folders_and_duplicates(plain: FakeFolderApi, tmp_path: Path) -> None:
    extra = make(tmp_path, "D", "Work", "Clients")
    dup = Path(str(plain.paths["downloads"]).upper())  # same folder, other case
    folders = resolve_watched_folders(plain, extra=[extra, dup])
    assert [f.name for f in folders][-1] == "extra"
    assert folders[-1].path == extra and folders[-1].source == "settings"
    assert len(folders) == 5  # duplicate Downloads dropped


def test_only_selected_known_folders(plain: FakeFolderApi) -> None:
    folders = resolve_watched_folders(plain, known=["downloads"])
    assert [f.name for f in folders] == ["downloads"]


def test_watch_roots_drop_nested(plain: FakeFolderApi) -> None:
    roots = watch_roots(resolve_watched_folders(plain))
    assert [f.name for f in roots] == ["desktop", "downloads", "pictures"]  # screenshots nested


def test_folder_for_picks_most_specific(plain: FakeFolderApi) -> None:
    folders = resolve_watched_folders(plain)
    shot = plain.paths["screenshots"] / "Screenshot 2026-11-28.png"
    pic = plain.paths["pictures"] / "holiday.jpg"
    f_shot, f_pic = folder_for(shot, folders), folder_for(pic, folders)
    assert f_shot is not None and f_shot.name == "screenshots"
    assert f_pic is not None and f_pic.name == "pictures"
    assert folder_for(Path("C:/elsewhere/a.txt"), folders) is None


@pytest.mark.parametrize(
    ("child", "parent", "inside"),
    [
        (r"C:\Users\PC\Desktop\a.txt", r"C:\Users\PC\Desktop", True),
        (r"c:/users/pc/desktop", r"C:\Users\PC\Desktop\\", True),
        (r"C:\Users\PC\DesktopOld\a.txt", r"C:\Users\PC\Desktop", False),
        (r"C:\Users\PC", r"C:\Users\PC\Desktop", False),
    ],
)
def test_is_within(child: str, parent: str, inside: bool) -> None:
    assert is_within(child, parent) is inside


def test_settings_defaults_and_validation(tmp_path: Path) -> None:
    s = load_settings()
    assert s.watched_known_folders == ["desktop", "downloads", "pictures", "screenshots"]
    assert s.extra_watched_folders == []
    s2 = load_settings(watched_known_folders=["downloads"], extra_watched_folders=[tmp_path])
    assert s2.extra_watched_folders == [tmp_path]
    with pytest.raises(ConfigError):
        load_settings(watched_known_folders=["documents"])
