"""Find heavy dev artifact folders, explain them, and delete them safely."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass
from pathlib import Path

from why_fan_loud.text import human_bytes, untouched

# What each folder is and how to get it back.
ARTIFACTS: dict[str, str] = {
    "node_modules": "Installed JavaScript packages. `npm install` brings them back.",
    ".venv": "Python virtual environment. Recreate it and reinstall your requirements.",
    "venv": "Python virtual environment. Recreate it and reinstall your requirements.",
    "target": "Rust or Java build output. The next build recreates it.",
    ".next": "Next.js build cache. The next `next dev` or `next build` recreates it.",
    "dist": "Build output. Your build command recreates it.",
    "build": "Build output. Your build command recreates it.",
    "__pycache__": "Compiled Python files. Python recreates them on the next run.",
    ".pytest_cache": "Pytest's memory of the last run. Pytest recreates it.",
    ".ruff_cache": "Ruff's lint cache. Ruff recreates it.",
}

# "build", "dist" and "target" are also ordinary folder names. They only count as build
# output when they sit next to a file that says a build tool put them there.
_MANIFESTS: dict[str, frozenset[str]] = {
    "target": frozenset({"Cargo.toml", "pom.xml", "build.sbt"}),
    "dist": frozenset({"package.json", "pyproject.toml", "setup.py", "setup.cfg"}),
    "build": frozenset({
        "package.json", "pyproject.toml", "setup.py", "setup.cfg", "build.gradle",
        "build.gradle.kts", "CMakeLists.txt", "meson.build", "pubspec.yaml",
    }),
}  # fmt: skip

_SYSTEM_DIRS = frozenset({
    "/bin", "/boot", "/dev", "/etc", "/lib", "/lib32", "/lib64", "/nix", "/proc", "/run", "/sbin",
    "/snap", "/sys", "/usr", "/var", "/Applications", "/Library", "/System", "/Volumes", "/cores",
    "/private",
})  # fmt: skip
_NEVER_A_ROOT = (
    "/bin", "/boot", "/dev", "/etc", "/lib", "/lib64", "/proc", "/sbin", "/sys", "/usr",
    "/Applications", "/Library", "/System", "/private/etc",  # macOS; /etc is a link to the last one
)  # fmt: skip
_HOME_SKIPS = ("Library", "Applications", "snap", "go/pkg")
_BUNDLE_SUFFIXES = (".app", ".framework", ".photoslibrary")

Cancelled = Callable[[], bool]


def _never() -> bool:
    return False


@dataclass(frozen=True, slots=True)
class CacheDir:
    path: str
    kind: str
    size: int  # bytes that deleting it really gives back
    shared: int  # bytes hard-linked from elsewhere (pnpm, uv): deleting frees nothing
    modified: float

    @property
    def hint(self) -> str:
        return ARTIFACTS[self.kind]

    @property
    def age(self) -> float:
        return max(time.time() - self.modified, 0.0)

    @property
    def reason(self) -> str:
        """'1.4 GB · untouched 47 days'"""
        text = f"{human_bytes(self.size)} · {untouched(self.age)}"
        if self.shared > self.size:
            text += f" · {human_bytes(self.shared)} more is shared with a package store"
        return text


@dataclass(frozen=True, slots=True)
class Usage:
    size: int
    shared: int
    modified: float


class MountInside(Exception):
    """Another filesystem is mounted inside the folder, so it is not ours to delete."""


# --------------------------------------------------------------------------- #
# Finding
# --------------------------------------------------------------------------- #


def check_root(path: str | os.PathLike[str]) -> str:
    """Resolve the folder to scan. Raises ValueError with a readable reason."""
    root = os.path.realpath(os.path.expanduser(os.fspath(path)))
    if not os.path.isdir(root):
        raise ValueError(f"{os.fspath(path)} is not a folder")
    if any(root == system or root.startswith(system + "/") for system in _NEVER_A_ROOT):
        raise ValueError(f"{root} is a system folder; pick a workspace instead")
    if not os.access(root, os.R_OK | os.X_OK):
        raise ValueError(f"you do not have permission to read {root}")
    return root


def classify_dir(path: str, siblings: Collection[str]) -> str | None:
    """Return the artifact kind if `path` is disposable build or dependency output."""
    name = os.path.basename(path)
    if name not in ARTIFACTS:
        return None
    if name == "node_modules":
        # …/lib/node_modules without a package.json holds globally installed CLIs.
        parent = os.path.basename(os.path.dirname(path))
        return None if parent == "lib" and "package.json" not in siblings else name
    if name == "venv":
        return name if os.path.isfile(os.path.join(path, "pyvenv.cfg")) else None
    if name in _MANIFESTS:
        if _MANIFESTS[name].isdisjoint(siblings) or _has_committed_files(path):
            return None
    return name


def _has_committed_files(path: str) -> bool:
    """True when git tracks files in here, which makes it source code and not output."""
    git = shutil.which("git")
    if git is None:
        return False
    parent, name = os.path.split(path)
    try:
        done = subprocess.run(
            # fsmonitor is off because a repository's own config could make it run a program.
            [git, "-c", "core.fsmonitor=false", "-C", parent, "ls-files", "--", name],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
            env={**os.environ, "LC_ALL": "C", "GIT_OPTIONAL_LOCKS": "0"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return True  # cannot tell, so leave it alone
    if done.returncode == 0:
        return bool(done.stdout.strip())
    return b"not a git repository" not in done.stderr


def _skipped_paths() -> set[str]:
    home = os.path.realpath(Path.home())  # the scan walks real paths, so compare with those
    return set(_SYSTEM_DIRS) | {os.path.join(home, name) for name in _HOME_SKIPS}


def find_artifacts(
    root: str,
    *,
    cancelled: Cancelled = _never,
    on_folder: Callable[[], None] = lambda: None,
) -> Iterator[tuple[str, str]]:
    """Walk `root` and yield (path, kind). Never follows symlinks or leaves the filesystem.

    Hidden folders are not entered: ~/.nvm, ~/.vscode, ~/.cargo and friends hold installed
    tools whose own node_modules and dist folders must stay.
    """
    skipped = _skipped_paths()
    device = os.lstat(root).st_dev
    stack = [root]
    while stack and not cancelled():
        folder = stack.pop()
        try:
            if os.lstat(folder).st_dev != device:
                continue
            with os.scandir(folder) as listing:
                entries = list(listing)
        except OSError:
            continue
        on_folder()
        siblings = {entry.name for entry in entries}
        if "conda-meta" in siblings:  # a conda installation, not a project
            continue
        for entry in entries:
            try:
                if not entry.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if entry.path in skipped:
                continue
            if kind := classify_dir(entry.path, siblings):
                yield entry.path, kind
            elif not (
                entry.name.startswith(".")
                or entry.name in ("node_modules", "site-packages")
                or entry.name.endswith(_BUNDLE_SUFFIXES)
            ):
                stack.append(entry.path)


def measure(path: str, *, cancelled: Cancelled = _never) -> Usage | None:
    """Real disk usage and newest change inside `path`. None if cancelled."""
    top = os.lstat(path)
    size = top.st_blocks * 512
    newest = top.st_mtime
    links: dict[int, list[int]] = {}  # inode -> [links not seen yet, bytes]
    stack = [path]
    while stack:
        if cancelled():
            return None
        try:
            with os.scandir(stack.pop()) as listing:
                entries = list(listing)
        except OSError:
            continue
        for entry in entries:
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if info.st_dev != top.st_dev:
                raise MountInside(entry.path)
            newest = max(newest, info.st_mtime)
            used = info.st_blocks * 512
            if stat.S_ISDIR(info.st_mode):
                size += used
                stack.append(entry.path)
            elif info.st_nlink > 1:
                links.setdefault(info.st_ino, [info.st_nlink, used])[0] -= 1
            else:
                size += used
    size += sum(used for missing, used in links.values() if missing <= 0)
    shared = sum(used for missing, used in links.values() if missing > 0)
    return Usage(size, shared, min(newest, time.time()))


def scan(
    root: str,
    *,
    cancelled: Cancelled = _never,
    on_folder: Callable[[], None] = lambda: None,
) -> Iterator[CacheDir]:
    """Yield every deletable artifact folder under `root`, in the order they are found."""
    for path, kind in find_artifacts(root, cancelled=cancelled, on_folder=on_folder):
        if refusal(path, root):
            continue
        try:
            usage = measure(path, cancelled=cancelled)
        except (OSError, MountInside):
            continue
        if usage is None:
            return
        yield CacheDir(path, kind, usage.size, usage.shared, usage.modified)


def by_size(caches: Collection[CacheDir]) -> list[CacheDir]:
    return sorted(caches, key=lambda cache: (-cache.size, cache.path))


# --------------------------------------------------------------------------- #
# Deleting
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class DeleteResult:
    ok: bool
    freed: int = 0
    reason: str = ""


def _contains(folder: str, path: str) -> bool:
    return path == folder or path.startswith(folder + os.sep)


def refusal(path: str, root: str) -> str | None:
    """Why this folder must not be deleted, or None if it is fair game."""
    if not os.path.isabs(path) or path != os.path.normpath(path):
        return "the path is not absolute"
    if os.path.islink(path):
        return "it is a symlink"
    if not os.path.isdir(path):
        return "it is not there any more"
    if os.path.realpath(path) != path:
        return "its real location is somewhere else"
    if path == root or not _contains(root.rstrip(os.sep), path):
        return "it is outside the folder you asked to scan"
    if os.path.ismount(path):
        return "another disk is mounted there"
    if os.lstat(path).st_uid != os.getuid():
        return "it belongs to another user"
    for mine in (sys.prefix, os.path.dirname(__file__), _cwd()):
        if mine and _contains(path, os.path.realpath(mine)):
            return "why-fan-loud is running from it"
    return None


def _cwd() -> str:
    try:
        return os.getcwd()
    except OSError:
        return ""


def delete(cache: CacheDir, root: str, *, dry_run: bool = False) -> DeleteResult:
    """Delete one artifact folder. Every check runs again right before anything is removed."""
    if reason := refusal(cache.path, root):
        return DeleteResult(False, reason=reason)
    try:
        siblings = os.listdir(os.path.dirname(cache.path))
        if classify_dir(cache.path, siblings) != cache.kind:
            return DeleteResult(False, reason="it no longer looks like build output")
        before = measure(cache.path)
    except MountInside:
        return DeleteResult(False, reason="another disk is mounted inside it")
    except OSError as error:
        return DeleteResult(False, reason=error.strerror or str(error))
    assert before is not None  # measure() only returns None when cancelled
    if dry_run:
        return DeleteResult(True, freed=before.size)

    shutil.rmtree(cache.path, ignore_errors=True)
    if not os.path.lexists(cache.path):
        return DeleteResult(True, freed=before.size)
    left = measure(cache.path)
    freed = max(before.size - (left.size if left else before.size), 0)
    return DeleteResult(False, freed=freed, reason="some files could not be removed (permissions?)")
