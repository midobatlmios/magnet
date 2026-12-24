"""Branch and web address of a Git repository (spec §5.1, roadmap M3.3).

Reads ``HEAD`` and ``config`` directly and never starts Git: a repository can make Git
run programs (hooks, fsmonitor), and discovery also looks at other people's code.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from magnet.files.metadata import read_head

MAX_BYTES = 256 * 1024
_WEB_SCHEMES = frozenset({"http", "https", "ssh", "git", "git+ssh"})
# git@host:owner/repo. The host needs a dot: "C:\x" is a folder, "work:me/x" an SSH nickname.
_SCP = re.compile(r"(?:[^@/\s]+@)?([\w-]+(?:\.[\w-]+)+):(?!//)(\S+)")
_SECTION = re.compile(r'\[\s*remote\s+"((?:[^"\\]|\\.)*)"\s*\]', re.IGNORECASE)
_URL = re.compile(r"url\s*=\s*(.*)", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class GitInfo:
    branch: str | None = None  # None: a commit without a branch is checked out
    remote_url: str | None = None  # cleaned, see ``clean_remote``


def clean_remote(url: str) -> str | None:
    """``https://host/owner/repo``: no user name, password, token, ``.git`` or query.

    None if it is not a web address of a repository (a local folder, a bare host).
    """
    url = url.strip()
    scp = _SCP.fullmatch(url)
    if scp is not None:
        host, path, port = scp[1], scp[2], None
    else:
        try:
            parts = urlsplit(url)
            if parts.scheme not in _WEB_SCHEMES or not parts.hostname:
                return None
            host, path = parts.hostname, parts.path
            # an SSH port says nothing about the web site
            port = parts.port if parts.scheme in ("http", "https") else None
        except ValueError:
            return None
    path = path.split("?")[0].split("#")[0].strip("/").removesuffix(".git").strip("/")
    if not path:
        return None  # would match every project on that host
    return f"https://{host.casefold()}{f':{port}' if port else ''}/{path}"


def read(repository: str) -> GitInfo:
    """What can be read; a damaged repository simply has less to say."""
    git_dir = _git_dir(Path(repository))
    if git_dir is None:
        return GitInfo()
    head = _text(git_dir / "HEAD").strip()
    branch = head.removeprefix("ref: refs/heads/") if head.startswith("ref: refs/heads/") else None
    common = _text(git_dir / "commondir").strip()  # worktrees share the main repository's config
    config_dir = _inside(git_dir, common) if common else git_dir
    remotes = {} if config_dir is None else _remotes(_text(config_dir / "config"))
    url = remotes.get("origin") or next(iter(remotes.values()), None)
    return GitInfo(branch or None, None if url is None else clean_remote(url))


def _git_dir(repository: Path) -> Path | None:
    git = repository / ".git"
    if git.is_dir():
        return git
    kind, _, target = _text(git).partition(":")
    return _inside(repository, target.strip()) if kind.strip() == "gitdir" else None


def _inside(base: Path, target: str) -> Path | None:
    """Follow a path written in a Git file, but never to a network address."""
    path = os.path.normpath(base / target)
    return None if not target or path.startswith(("\\\\", "//")) else Path(path)


def _text(path: Path) -> str:
    """With full sharing: Git saves these files by renaming a new one over them."""
    if "\0" in str(path):  # Windows would read the path only up to there
        return ""
    return (read_head(str(path), MAX_BYTES) or b"").decode("utf-8", errors="replace")


def _remotes(config: str) -> dict[str, str]:
    """Remote name -> its first URL, in file order."""
    found: dict[str, str] = {}
    remote: str | None = None
    for raw in config.splitlines():
        line = raw.strip()
        if line.startswith("["):
            section = _SECTION.match(line)
            remote = None if section is None else section[1]
            line = line.partition("]")[2].strip()
        url = _URL.fullmatch(line)
        if remote is not None and url is not None:
            value = url[1].strip()
            if value.startswith('"'):
                value = value[1:].partition('"')[0]
            else:
                value = re.split(r"\s[#;]", value)[0].strip()
            if value:
                found.setdefault(remote, value)
    return found
