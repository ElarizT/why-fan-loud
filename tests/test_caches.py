import os
import shutil
import subprocess
import sys
import time

import pytest

from why_fan_loud import caches
from why_fan_loud.caches import CacheDir, check_root, classify_dir, delete, measure, refusal, scan

DAY = 86400


@pytest.fixture
def root(tmp_path):
    return os.path.realpath(tmp_path)


def make(root, *files, size=4096):
    for name in files:
        path = os.path.join(root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(os.urandom(size))


def found(root):
    return {os.path.relpath(cache.path, root): cache for cache in scan(root)}


def test_finds_every_kind_of_artifact(root):
    make(
        root,
        "web/package.json", "web/node_modules/a/index.js", "web/.next/cache/x", "web/dist/app.js",
        "web/build/app.js", "api/pyproject.toml", "api/.venv/lib/x.py", "api/venv/pyvenv.cfg",
        "api/src/__pycache__/x.pyc", "api/.pytest_cache/v", "api/.ruff_cache/v",
        "cli/Cargo.toml", "cli/target/debug/cli",
    )  # fmt: skip
    assert set(found(root)) == {
        "web/node_modules", "web/.next", "web/dist", "web/build", "api/.venv", "api/venv",
        "api/src/__pycache__", "api/.pytest_cache", "api/.ruff_cache", "cli/target",
    }  # fmt: skip


def test_does_not_look_inside_artifacts(root):
    make(root, "web/node_modules/a/node_modules/b/index.js", "web/node_modules/a/package.json")
    make(root, "web/node_modules/a/dist/x.js")
    assert set(found(root)) == {"web/node_modules"}


def test_ordinary_folders_with_artifact_names_are_left_alone(root):
    make(root, "Photos/build/house.jpg", "archery/target/score.txt", "music/dist/pedal.wav")
    make(root, "notes/venv/diagram.txt")
    assert found(root) == {}


def test_hidden_and_global_tool_folders_are_left_alone(root):
    make(root, ".nvm/versions/lib/node_modules/npm/index.js", ".vscode/ext/node_modules/a/i.js")
    make(root, "n/lib/node_modules/npm/index.js")
    make(root, "miniconda3/conda-meta/history", "miniconda3/lib/__pycache__/x.pyc")
    assert found(root) == {}


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_build_folder_committed_to_git_is_source_code(root):
    make(root, "app/package.json", "app/build/release.js", "app/dist/bundle.js")
    git = ["git", "-C", os.path.join(root, "app")]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "package.json", "build"], check=True)
    assert set(found(root)) == {"app/dist"}


def test_never_follows_symlinks(root, tmp_path_factory):
    outside = os.path.realpath(tmp_path_factory.mktemp("outside"))
    make(outside, "node_modules/a/index.js", "proj/node_modules/a/index.js")
    os.makedirs(os.path.join(root, "web"))
    os.symlink(os.path.join(outside, "node_modules"), os.path.join(root, "web/node_modules"))
    os.symlink(os.path.join(outside, "proj"), os.path.join(root, "proj"))
    assert found(root) == {}


def test_size_age_and_reason(root):
    make(root, "web/node_modules/a.bin", size=300_000)
    long_ago = time.time() - 47 * DAY - 60
    for name in ("web/node_modules/a.bin", "web/node_modules"):
        os.utime(os.path.join(root, name), (long_ago, long_ago))
    cache = found(root)["web/node_modules"]
    assert 300_000 <= cache.size <= 330_000
    assert cache.reason.endswith("KB · untouched 47 days")


def test_hard_links_only_count_when_deleting_frees_them(root):
    make(root, "store/pkg.bin", "web/node_modules/own.bin", size=200_000)
    os.link(os.path.join(root, "store/pkg.bin"), os.path.join(root, "web/node_modules/pkg.bin"))
    os.link(
        os.path.join(root, "web/node_modules/own.bin"), os.path.join(root, "web/node_modules/own2.bin")
    )
    usage = measure(os.path.join(root, "web/node_modules"))
    assert 200_000 <= usage.size < 250_000  # own.bin once, pkg.bin not at all
    assert 200_000 <= usage.shared < 210_000


def test_by_size_puts_the_biggest_first(root):
    make(root, "a/node_modules/x", size=10_000)
    make(root, "b/node_modules/x", size=500_000)
    ordered = caches.by_size(list(scan(root)))
    assert [os.path.relpath(cache.path, root) for cache in ordered] == ["b/node_modules", "a/node_modules"]


def test_scan_can_be_cancelled(root):
    make(root, *(f"p{n}/node_modules/x" for n in range(5)))
    assert list(scan(root, cancelled=lambda: True)) == []


def test_strange_folder_names_survive(root):
    make(root, "app/[slug]/node_modules/x", "app/new\nline/node_modules/x")
    assert len(found(root)) == 2


# -- roots ------------------------------------------------------------------- #


def test_check_root(root):
    assert check_root(root) == root
    make(root, "file.txt")
    for bad in (os.path.join(root, "missing"), os.path.join(root, "file.txt"), "/usr", "/etc", "/proc/1"):
        with pytest.raises(ValueError):
            check_root(bad)


@pytest.mark.parametrize("real", ["/private/etc", "/Applications/Some.app/Contents", "/Library/Developer"])
def test_check_root_refuses_macos_system_folders(monkeypatch, real):
    # On macOS /etc is a link to /private/etc. Faked here so the rule is tested on Linux too.
    monkeypatch.setattr(os.path, "realpath", lambda path: real)
    monkeypatch.setattr(os.path, "isdir", lambda path: True)
    with pytest.raises(ValueError, match="system folder"):
        check_root("/etc")


def test_home_folders_are_skipped_when_home_is_a_link(root, monkeypatch):
    make(root, "real/go/pkg/tool/node_modules/a.js", "real/code/node_modules/a.js")
    os.symlink(os.path.join(root, "real"), os.path.join(root, "home"))
    monkeypatch.setenv("HOME", os.path.join(root, "home"))
    assert set(found(check_root("~"))) == {"code/node_modules"}


# -- deleting ---------------------------------------------------------------- #


def test_delete_removes_only_that_folder(root):
    make(root, "web/package.json", "web/src/app.js", "web/node_modules/a.bin", size=100_000)
    cache = found(root)["web/node_modules"]
    result = delete(cache, root)
    assert result.ok and result.freed == cache.size
    assert sorted(os.listdir(os.path.join(root, "web"))) == ["package.json", "src"]


def test_dry_run_deletes_nothing(root):
    make(root, "web/node_modules/a.bin", size=100_000)
    cache = found(root)["web/node_modules"]
    result = delete(cache, root, dry_run=True)
    assert result.ok and result.freed == cache.size
    assert os.path.exists(os.path.join(root, "web/node_modules/a.bin"))


def test_delete_does_not_follow_symlinks_inside(root):
    make(root, "precious/thesis.txt", "web/node_modules/a.js")
    os.symlink(os.path.join(root, "precious"), os.path.join(root, "web/node_modules/linked"))
    assert delete(found(root)["web/node_modules"], root).ok
    assert os.path.exists(os.path.join(root, "precious/thesis.txt"))


def fake(path, kind="node_modules"):
    return CacheDir(path, kind, 1, 0, 0.0)


def test_delete_refuses_anything_suspicious(root, tmp_path_factory):
    outside = os.path.realpath(tmp_path_factory.mktemp("outside"))
    make(outside, "node_modules/a.js")
    make(root, "web/src/app.js", "web/node_modules/a.js", "Photos/build/house.jpg")
    os.symlink(outside, os.path.join(root, "link"))
    refused = [
        fake(root),
        fake(os.path.join(outside, "node_modules")),
        fake(os.path.join(root, "link/node_modules")),
        fake(os.path.join(root, "web/../web/node_modules")),
        fake(os.path.join(root, "gone/node_modules")),
        fake(os.path.join(root, "web/src")),
        fake(os.path.join(root, "Photos/build"), "build"),
        fake("node_modules"),
    ]
    for cache in refused:
        assert not delete(cache, root).ok, cache.path
    for path in (f"{outside}/node_modules/a.js", f"{root}/web/src/app.js", f"{root}/Photos/build/house.jpg"):
        assert os.path.exists(path)


def test_refuses_the_environment_it_runs_from(root, monkeypatch):
    make(root, "tool/.venv/pyvenv.cfg")
    monkeypatch.setattr(sys, "prefix", os.path.join(root, "tool/.venv"))
    assert "running from it" in refusal(os.path.join(root, "tool/.venv"), root)
    assert found(root) == {}


def test_same_name_prefix_is_not_inside(root):
    make(root, "work/x", "work-old/node_modules/a.js")
    assert "outside" in refusal(os.path.join(root, "work-old/node_modules"), os.path.join(root, "work"))


@pytest.mark.skipif(os.getuid() == 0, reason="root ignores file permissions")
def test_partial_delete_reports_what_was_really_freed(root):
    make(root, "web/node_modules/a.bin", "web/node_modules/locked/b.bin", size=100_000)
    locked = os.path.join(root, "web/node_modules/locked")
    cache = found(root)["web/node_modules"]
    os.chmod(locked, 0o500)
    try:
        result = delete(cache, root)
        assert not result.ok
        assert 100_000 <= result.freed < cache.size
    finally:
        os.chmod(locked, 0o700)


def test_classify_dir_only_knows_listed_names():
    assert classify_dir("/x/src", {"package.json"}) is None
    assert classify_dir("/x/node_modules", {"package.json"}) == "node_modules"
