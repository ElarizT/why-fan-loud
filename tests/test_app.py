"""Drive the real UI headlessly, with fake processes and a temporary workspace."""

import asyncio
import os
import subprocess
import sys

import pytest
from textual.widgets import DataTable, Static

from why_fan_loud import app as app_module
from why_fan_loud import cli
from why_fan_loud.app import ConfirmScreen, FanLoudApp
from why_fan_loud.processes import ProcInfo, StopResult, StopStatus, Tool


def proc(pid, label, rss, cpu=0.0, cwd="/srv/[slug]"):
    return ProcInfo(
        pid=pid, create_time=1.0, name="node", tool=Tool("node", label, "hint"), is_dev=True,
        rss=rss, cpu=cpu, cpu_seconds=1.0, uptime=90_000.0, ports=(3000,), cwd=cwd,
    )  # fmt: skip


@pytest.fixture
def root(tmp_path, monkeypatch):
    root = os.path.realpath(tmp_path)
    for name, size in (("big", 400_000), ("[small]", 50_000)):
        os.makedirs(f"{root}/{name}/node_modules")
        with open(f"{root}/{name}/node_modules/x.bin", "wb") as handle:
            handle.write(os.urandom(size))
    procs = [proc(4001, "Server A", 300 * 1024**2), proc(4002, "Server B", 100 * 1024**2)]
    gone = set()
    monkeypatch.setattr(
        app_module.ProcessMonitor, "sample", lambda self: [p for p in procs if p.pid not in gone]
    )

    def fake_stop(info, guard, *, force=False, dry_run=False):
        if info.pid == 4002 and not force and not dry_run:
            return StopResult(StopStatus.STILL_RUNNING)
        if not dry_run:
            gone.add(info.pid)
        return StopResult(StopStatus.STOPPED, freed=info.rss)

    monkeypatch.setattr(app_module, "stop_process", fake_stop)
    monkeypatch.setattr(app_module, "SECOND_SAMPLE_AFTER", 0.05)
    monkeypatch.setattr(app_module, "docker_usage", lambda **_: None)
    return root


def drive(root, scenario, **options):
    async def run():
        app = FanLoudApp(root, **options)
        async with app.run_test(size=(120, 36)) as pilot:
            await until(pilot, lambda: app.screen.samples >= 2 and not app.screen.scanning)
            await pilot.pause()
            assert app.screen.proc_table.row_count == 2  # shown at once, not one sample later
            await scenario(app, pilot)

    asyncio.run(run())


async def until(pilot, condition):
    for _ in range(100):
        await pilot.pause(0.05)
        if condition():
            return
    raise AssertionError("timed out")


def text_of(app, selector):
    return str(app.screen.query_one(selector, Static).content)


def test_kill_asks_first_and_updates_the_scoreboard(root):
    async def scenario(app, pilot):
        main = app.screen
        assert main.proc_table.row_count == 2
        await pilot.press("k", "enter")  # Cancel has the focus
        await pilot.pause()
        assert main.killed == 0

        await pilot.press("k")
        await until(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        await pilot.press("y")
        await until(pilot, lambda: main.killed == 1)
        assert text_of(app, "#totals") == "Killed: 1 | RAM freed: 300 MB | Disk freed: 0 B"
        assert main.proc_table.row_count == 1

    drive(root, scenario)


def test_sigkill_is_offered_when_sigterm_is_ignored(root):
    async def scenario(app, pilot):
        main = app.screen
        await pilot.press("down", "k")
        await until(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        first = app.screen
        await pilot.press("y")
        await until(pilot, lambda: isinstance(app.screen, ConfirmScreen) and app.screen is not first)
        assert main.killed == 0
        await pilot.press("y")
        await until(pilot, lambda: main.killed == 1)

    drive(root, scenario)


def test_delete_shows_the_exact_path_and_updates_the_scoreboard(root):
    async def scenario(app, pilot):
        main = app.screen
        await pilot.press("tab")
        await until(pilot, lambda: main.cache_table.row_count == 2)
        await pilot.press("d")
        await until(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        assert f"{root}/big/node_modules" in text_of(app, "#dialog-body")
        assert "KB" in text_of(app, "#dialog-title")
        await pilot.press("y")
        await until(pilot, lambda: main.disk_freed > 0)
        assert not os.path.exists(f"{root}/big/node_modules")
        assert os.path.exists(f"{root}/[small]/node_modules")
        assert main.cache_table.row_count == 1

    drive(root, scenario)


def test_dry_run_is_labelled_and_touches_nothing(root):
    async def scenario(app, pilot):
        main = app.screen
        assert "DRY RUN" in text_of(app, "#title")
        await pilot.press("k")
        await until(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        await pilot.press("y")
        await until(pilot, lambda: main.killed == 1)
        await pilot.press("tab")
        await until(pilot, lambda: main.cache_table.row_count == 2)
        await pilot.press("d")
        await until(pilot, lambda: isinstance(app.screen, ConfirmScreen))
        await pilot.press("y")
        await until(pilot, lambda: main.disk_freed > 0)
        assert os.path.exists(f"{root}/big/node_modules/x.bin")
        assert "(simulated)" in text_of(app, "#totals")
        assert main.cache_table.row_count == 1  # hidden, so it cannot be counted twice

    drive(root, scenario, dry_run=True)


def test_tab_and_keys_follow_the_active_tab(root):
    async def scenario(app, pilot):
        main = app.screen
        assert app.focused is main.proc_table
        assert main.check_action("kill", ()) is True
        assert main.check_action("delete", ()) is None
        await pilot.press("tab")
        await until(pilot, lambda: app.focused is main.cache_table)
        await pilot.press("k")
        await pilot.pause()
        assert app.screen is main
        await pilot.press("tab")
        await until(pilot, lambda: app.focused is main.proc_table)

    drive(root, scenario)


def test_cursor_stays_on_the_same_process_when_the_order_changes(root):
    async def scenario(app, pilot):
        main = app.screen
        await pilot.press("down")
        assert main._selected_proc().pid == 4002
        main.procs = [proc(4002, "Server B", 1, cpu=90.0), proc(4001, "Server A", 1)]
        main._show_procs()
        assert main.query_one("#proc-table", DataTable).cursor_row == 0
        assert main._selected_proc().pid == 4002

    drive(root, scenario)


def test_the_busiest_process_is_selected_at_launch(root, monkeypatch):
    """CPU% is 0 in the first sample, so showing that one would select the biggest instead."""
    samples = iter([
        [proc(4001, "Big", 300), proc(4002, "Busy", 100)],
        [proc(4002, "Busy", 100, cpu=99.0), proc(4001, "Big", 300)],
    ])  # fmt: skip
    last = []

    def sample(self):
        last[:] = next(samples, last)
        return list(last)

    monkeypatch.setattr(app_module.ProcessMonitor, "sample", sample)

    async def scenario(app, pilot):
        assert app.screen._selected_proc().pid == 4002

    drive(root, scenario)


def test_the_biggest_folder_starts_selected_even_when_found_last(root):
    async def scenario(app, pilot):
        main = app.screen
        everything = dict(main.caches)

        # A new scan has found one small folder when a resize redraws the table.
        main.cache_table.clear()
        main.auto_selected = None
        main.caches = {path: cache for path, cache in everything.items() if "[small]" in path}
        main._show_caches()
        assert "[small]" in main._selected_cache().path
        main.caches = everything
        main.post_message(app_module.ScanFinished(main.scan_id, 0.1))
        await pilot.pause()
        assert "/big/" in main._selected_cache().path

        await pilot.press("tab", "down")
        await pilot.pause()
        main._show_caches()
        assert "[small]" in main._selected_cache().path  # the user's own choice stays

        await pilot.press("r")
        await until(pilot, lambda: not main.scanning)
        assert "/big/" in main._selected_cache().path

    drive(root, scenario)


def test_small_terminal_does_not_crash(root):
    async def run():
        app = FanLoudApp(root)
        async with app.run_test(size=(40, 12)) as pilot:
            await until(pilot, lambda: app.screen.samples >= 2 and not app.screen.scanning)
            await pilot.resize_terminal(200, 60)
            await pilot.pause()
            await pilot.press("tab", "r", "q")

    asyncio.run(run())


# -- command line ------------------------------------------------------------ #


def test_scan_prints_a_report_and_deletes_nothing(root):
    done = subprocess.run(
        [sys.executable, "-m", "why_fan_loud", "--scan", "--path", root],
        capture_output=True, text=True, timeout=60,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    assert "Disk free" in done.stdout
    assert "big/node_modules" in done.stdout
    assert "[small]/node_modules" in done.stdout
    assert os.path.exists(f"{root}/big/node_modules/x.bin")


def test_bad_path_is_a_clear_error(root, capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.main(["--scan", "--path", f"{root}/nope"])
    assert stopped.value.code == 2
    assert "is not a folder" in capsys.readouterr().err
