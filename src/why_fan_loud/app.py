"""The interactive terminal UI."""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.coordinate import Coordinate
from textual.message import Message
from textual.screen import ModalScreen, Screen
from textual.theme import Theme
from textual.widgets import Button, DataTable, Footer, Static, TabbedContent, TabPane
from textual.worker import get_current_worker

from why_fan_loud.caches import CacheDir, DeleteResult, by_size, delete, scan
from why_fan_loud.docker import DockerUsage, docker_usage
from why_fan_loud.processes import (
    HEAVY_CPU,
    HEAVY_RSS,
    ProcessMonitor,
    ProcInfo,
    StopResult,
    StopStatus,
    nothing_found,
    stop_process,
)
from why_fan_loud.system import read_stats, verdict
from why_fan_loud.text import (
    DAY,
    clean,
    human_bytes,
    human_duration,
    shorten_path,
    tilde,
    untouched,
)

GOOD, WARN, BAD = "#7ee787", "#f2cc60", "#ff7b72"
DIM, CYAN, FAN = "#8b949e", "#79c0ff", "#ffa657"

THEME = Theme(
    name="fan-loud",
    primary=FAN,
    secondary=CYAN,
    accent=FAN,
    success=GOOD,
    warning=WARN,
    error=BAD,
    foreground="#e6edf3",
    background="#0d1117",
    surface="#161b22",
    panel="#21262d",
    dark=True,
)

SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
SAMPLE_EVERY = 2.0
SECOND_SAMPLE_AFTER = 0.7
SMALL, BIG = 100 * 1024**2, 1024**3


def severity(value: float, warn: float, bad: float) -> str:
    return BAD if value >= bad else WARN if value >= warn else GOOD


def bar(fraction: float, width: int, colour: str) -> Text:
    filled = round(min(max(fraction, 0.0), 1.0) * width)
    return Text("━" * filled, style=colour).append("━" * (width - filled), style="#30363d")


def plural(count: int, word: str, many: str | None = None) -> str:
    return f"{count} {word if count == 1 else many or word + 's'}"


class ConfirmScreen(ModalScreen[bool]):
    """Yes/no question. Cancel has the focus, so a stray Enter does nothing."""

    BINDINGS = [
        Binding("y", "answer(True)", "Yes"),
        Binding("n,escape", "answer(False)", "Cancel"),
        Binding("left", "app.focus_previous", show=False),
        Binding("right", "app.focus_next", show=False),
    ]

    def __init__(self, title: str, body: Text, yes: str, *, dry_run: bool) -> None:
        super().__init__()
        self._title, self._body, self._yes, self._dry_run = title, body, yes, dry_run

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog", classes="dry-run" if self._dry_run else ""):
            yield Static(Text(self._title), id="dialog-title")
            yield Static(self._body, id="dialog-body")
            with Horizontal(id="dialog-buttons"):
                yield Button(Text("Cancel (n)"), id="no")
                yield Button(Text(f"{self._yes} (y)"), id="yes", variant="error")

    def on_mount(self) -> None:
        self.query_one("#no").focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")

    def action_answer(self, answer: bool) -> None:
        self.dismiss(answer)


@dataclass
class ProcsSampled(Message):
    procs: list[ProcInfo]


@dataclass
class ProcStopped(Message):
    info: ProcInfo
    result: StopResult
    forced: bool


@dataclass
class CacheFound(Message):
    scan_id: int
    cache: CacheDir


@dataclass
class ScanFinished(Message):
    scan_id: int
    seconds: float


@dataclass
class DockerChecked(Message):
    usage: DockerUsage | None


@dataclass
class CacheDeleted(Message):
    cache: CacheDir
    result: DeleteResult


LEFT_ALIGNED = {"What", "Port", "Last change", "Folder"}
Column = tuple[str, int]  # heading, width
Row = tuple[str, list[Text]]  # key, cells


class MainScreen(Screen[None]):
    AUTO_FOCUS = "#proc-table"
    BINDINGS = [
        Binding("k", "kill", "Kill process"),
        Binding("d", "delete", "Delete folder"),
        Binding("r", "rescan", "Rescan"),
        Binding("tab", "switch_tab", "Switch tab", priority=True),
        Binding("q", "quit", "Quit"),
    ]

    PROC_COLUMNS = (("What", 0), ("PID", 8), ("Port", 12), ("RAM", 8), ("CPU", 6), ("Uptime", 7))
    CACHE_COLUMNS = (("Size", 9), ("Last change", 20), ("Folder", 0))

    def __init__(self, root: str, *, dry_run: bool) -> None:
        super().__init__()
        self.root = root
        self.dry_run = dry_run
        self.monitor = ProcessMonitor()
        self.stats = read_stats(root)
        self.procs: list[ProcInfo] = []
        self.caches: dict[str, CacheDir] = {}
        self.killed = 0
        self.ram_freed = 0
        self.disk_freed = 0
        # Dry-run "victims" are only hidden, so they cannot be counted twice.
        self.simulated: set[str] = set()
        self.samples = 0
        self.sampling = False
        self.scan_id = 0
        self.scanning = False
        self.scan_seconds = 0.0
        self.folders_seen = 0
        self.caches_changed = False
        self.auto_selected: str | None = None
        self.deleting: str | None = None
        self.frame = 0

    # -- layout ------------------------------------------------------------ #

    def compose(self) -> ComposeResult:
        yield Static(self._title_text(), id="title", classes="dry-run" if self.dry_run else "")
        with Horizontal(id="scoreboard"):
            yield Static(id="cpu", classes="gauge")
            yield Static(id="ram", classes="gauge")
            yield Static(id="disk", classes="gauge")
        yield Static(id="verdict")
        yield Static(id="totals")
        with TabbedContent(initial="procs"):
            with TabPane("Dev processes", id="procs"):
                yield Static(id="proc-status", classes="status")
                yield DataTable(id="proc-table", cursor_type="row", zebra_stripes=True)
                yield Static(id="proc-detail", classes="detail")
            with TabPane("Disk hogs", id="disk-hogs"):
                yield Static(id="cache-status", classes="status")
                yield DataTable(id="cache-table", cursor_type="row", zebra_stripes=True)
                yield Static(id="docker")
                yield Static(id="cache-detail", classes="detail")
        yield Footer(show_command_palette=False)

    def _title_text(self) -> Text:
        if self.dry_run:
            return Text(
                "why-fan-loud   DRY RUN: kills and deletes are simulated, nothing is touched",
                style="bold",
            )
        text = Text("why-fan-loud", style=f"bold {FAN}")
        return text.append("   what dev junk is eating your machine", style=DIM)

    def on_mount(self) -> None:
        # The tab bar is for the mouse; Tab the key switches tabs and focus stays in the table.
        self.query_one("ContentTabs").can_focus = False
        self.proc_table.loading = True
        self.cache_table.loading = True
        self._refresh_scoreboard()
        self._refresh_totals()
        self.set_interval(1.0, self._tick_stats)
        self.set_interval(0.1, self._tick_spinner)
        self.set_interval(0.5, self._flush_caches)
        self.set_interval(SAMPLE_EVERY, self._sample)
        self.set_timer(SECOND_SAMPLE_AFTER, self._sample)  # the second sample is the first with CPU%
        self._sample()
        self._start_scan()

    @property
    def proc_table(self) -> DataTable[Text]:
        return self.query_one("#proc-table", DataTable)

    @property
    def cache_table(self) -> DataTable[Text]:
        return self.query_one("#cache-table", DataTable)

    @property
    def tabs(self) -> TabbedContent:
        return self.query_one(TabbedContent)

    def on_resize(self) -> None:
        self.call_after_refresh(self._show_procs)
        self.call_after_refresh(self._show_caches)
        self.call_after_refresh(self._refresh_scoreboard)

    # -- scoreboard -------------------------------------------------------- #

    def _tick_stats(self) -> None:
        self.stats = read_stats(self.root)
        self._refresh_scoreboard()

    def _refresh_scoreboard(self) -> None:
        stats = self.stats
        gauges = (
            ("cpu", "CPU ", f"{stats.cpu:.0f}%", "", stats.cpu / 100, (50, 80)),
            (
                "ram",
                "RAM ",
                human_bytes(stats.ram_used),
                f" of {human_bytes(stats.ram_total)}",
                stats.ram_fraction,
                (70, 85),
            ),
            (
                "disk",
                "Disk free ",
                human_bytes(stats.disk_free),
                f" of {human_bytes(stats.disk_total)}",
                stats.disk_used_fraction,
                (80, 95),
            ),
        )
        for name, label, value, rest, fraction, limits in gauges:
            widget = self.query_one(f"#{name}", Static)
            colour = severity(fraction * 100, *limits)
            text = Text(label, style=DIM).append(value, style=f"bold {colour}")
            text.append(rest + "\n", style=DIM)
            widget.update(text + bar(fraction, max(widget.size.width - 2, 8), colour))

        level, sentence = verdict(stats, self.procs)
        colour = {"good": GOOD, "warn": WARN, "bad": BAD}[level]
        text = Text("Why is your fan loud? ", style="bold", no_wrap=True, overflow="ellipsis")
        self.query_one("#verdict", Static).update(text.append(sentence, style=colour))

    def _refresh_totals(self) -> None:
        text = Text(no_wrap=True, overflow="ellipsis")
        for index, (label, value, active) in enumerate(
            (
                ("Killed: ", str(self.killed), self.killed),
                ("RAM freed: ", human_bytes(self.ram_freed), self.ram_freed),
                ("Disk freed: ", human_bytes(self.disk_freed), self.disk_freed),
            )
        ):
            text.append(" | " if index else "", style=DIM).append(label, style=DIM)
            text.append(value, style=f"bold {GOOD}" if active else "bold")
        if self.dry_run:
            text.append("  (simulated)", style=WARN)
        self.query_one("#totals", Static).update(text)

    def _tick_spinner(self) -> None:
        self.frame += 1
        if self.scanning or self.deleting:
            self._refresh_cache_status()

    # -- tables ------------------------------------------------------------ #

    def _layout(
        self, table: DataTable[Text], columns: Sequence[Column], flexible: int
    ) -> list[Column]:
        """Give the column at `flexible` whatever width the fixed ones leave over.

        Measured from the screen, because a hidden or loading table reports a size of 0.
        """
        margin, scrollbar = 2, 1
        used = sum(width + 2 * table.cell_padding for _, width in columns) + margin + scrollbar
        layout = list(columns)
        layout[flexible] = (columns[flexible][0], max(self.size.width - used, 20))
        return layout

    @staticmethod
    def _fill(table: DataTable[Text], layout: list[Column], rows: list[Row]) -> None:
        """Show `rows`, keeping the cursor on the same item even when it moves."""
        keys = [key for key, _ in rows]
        same_layout = [(str(c.label), c.width) for c in table.ordered_columns] == layout
        if same_layout and [row.key.value for row in table.ordered_rows] == keys:
            for y, (_, cells) in enumerate(rows):
                for x, cell in enumerate(cells):
                    if table.get_cell_at(Coordinate(y, x)) != cell:
                        table.update_cell_at(Coordinate(y, x), cell)
            return

        selected = selected_key(table)
        row_index, scroll = table.cursor_row, table.scroll_y
        table.clear(columns=not same_layout)
        if not same_layout:
            for label, width in layout:
                justify = "left" if label in LEFT_ALIGNED else "right"
                table.add_column(Text(label, justify=justify), width=width)
        for key, cells in rows:
            table.add_row(*cells, key=key)
        if rows:
            table.move_cursor(
                row=keys.index(selected) if selected in keys else min(row_index, len(rows) - 1),
                scroll=False,
            )
            table.scroll_to(y=scroll, animate=False)

    def _visible_procs(self) -> list[ProcInfo]:
        return [info for info in self.procs if info.key not in self.simulated]

    def _visible_caches(self) -> list[CacheDir]:
        return by_size([c for c in self.caches.values() if c.path not in self.simulated])

    def _show_procs(self) -> None:
        table = self.proc_table
        if self.samples < 2:
            return
        layout = self._layout(table, self.PROC_COLUMNS, flexible=0)
        width = layout[0][1]
        procs = self._visible_procs()
        rows: list[Row] = []
        for info in procs:
            ram = severity(info.rss, HEAVY_RSS, BIG)
            rows.append((
                info.key,
                [
                    self._proc_text(info, width),
                    Text(str(info.pid), style=DIM, justify="right"),
                    Text(info.ports_text or "-", style=CYAN if info.ports else DIM),
                    Text(human_bytes(info.rss), style=ram, justify="right"),
                    Text(f"{info.cpu:.0f}%", style=severity(info.cpu, HEAVY_CPU, 80), justify="right"),
                    Text(human_duration(info.uptime), style=DIM, justify="right"),
                ],
            ))  # fmt: skip
        self._fill(table, layout, rows)

        status = Text(no_wrap=True, overflow="ellipsis")
        if procs:
            total = human_bytes(sum(info.rss for info in procs))
            status.append(f"{plural(len(procs), 'process', 'processes')} using {total} RAM")
            status.append("  ·  busiest first, then biggest", style=DIM)
        else:
            status.append(nothing_found(), style=GOOD)
        self.query_one("#proc-status", Static).update(status)
        self.tabs.get_tab("procs").label = f"Dev processes ({len(procs)})"
        self._refresh_proc_detail()
        self.refresh_bindings()

    @staticmethod
    def _proc_text(info: ProcInfo, width: int) -> Text:
        text = Text(info.summary(width), no_wrap=True, overflow="ellipsis")
        text.stylize("bold", 0, min(len(info.tool.label), len(text)))
        colour = BAD if info.is_busy else WARN if info.activity.startswith("idle") else DIM
        text.highlight_words([info.activity], colour)
        return text

    def _show_caches(self) -> None:
        table = self.cache_table
        layout = self._layout(table, self.CACHE_COLUMNS, flexible=2)
        width = layout[2][1]
        rows: list[Row] = []
        for cache in self._visible_caches():
            stale = cache.age >= 30 * DAY
            path = clean(tilde(cache.path))
            shown = Text(shorten_path(path, width), no_wrap=True, overflow="ellipsis")
            shown.stylize(f"bold {CYAN}", max(len(shown) - len(cache.kind), 0))
            rows.append((
                cache.path,
                [
                    Text(human_bytes(cache.size), style=severity(cache.size, SMALL, BIG), justify="right"),
                    Text(untouched(cache.age), style=WARN if stale else DIM),
                    shown,
                ],
            ))  # fmt: skip
        self._fill(table, layout, rows)
        self._refresh_cache_status()
        self._refresh_cache_detail()
        self.refresh_bindings()

    def _refresh_cache_status(self) -> None:
        caches = self._visible_caches()
        total = human_bytes(sum(cache.size for cache in caches))
        text = Text(no_wrap=True, overflow="ellipsis")
        spinner = SPINNER[self.frame % len(SPINNER)]
        if self.deleting:
            text.append(f"{spinner} Deleting {clean(tilde(self.deleting))}…", style=WARN)
        elif self.scanning:
            text.append(f"{spinner} Scanning {clean(tilde(self.root))}", style=FAN)
            text.append(
                f"  ·  {plural(self.folders_seen, 'folder')} checked"
                f"  ·  {len(caches)} found so far, {total}"
            )
        elif caches:
            text.append(f"{total} you can get back", style=f"bold {GOOD}")
            text.append(
                f"  ·  {plural(len(caches), 'folder')} in {clean(tilde(self.root))}"
                f"  ·  scanned in {self.scan_seconds:.1f}s"
            )
        else:
            text.append(f"Nothing to clean up in {clean(tilde(self.root))}.", style=GOOD)
        self.query_one("#cache-status", Static).update(text)
        count = f"{len(caches)}{'…' if self.scanning else ''}"
        label = f"Disk hogs ({count} · {total})" if caches else f"Disk hogs ({count})"
        tab = self.tabs.get_tab("disk-hogs")
        if str(tab.label) != label:
            tab.label = label

    # -- selection --------------------------------------------------------- #

    def _selected_proc(self) -> ProcInfo | None:
        key = selected_key(self.proc_table)
        return next((info for info in self._visible_procs() if info.key == key), None)

    def _selected_cache(self) -> CacheDir | None:
        key = selected_key(self.cache_table)
        return self.caches.get(key) if key else None

    @on(DataTable.RowHighlighted, "#proc-table")
    def _refresh_proc_detail(self) -> None:
        info = self._selected_proc()
        text = Text(no_wrap=True, overflow="ellipsis")
        if info:
            text.append(f"{info.tool.label}\n", style="bold")
            text.append(f"{info.tool.hint}\n")
            text.append(info.command, style=DIM)
        self.query_one("#proc-detail", Static).update(text)

    @on(DataTable.RowHighlighted, "#cache-table")
    def _refresh_cache_detail(self) -> None:
        cache = self._selected_cache()
        text = Text(no_wrap=True, overflow="ellipsis")
        if cache:
            text.append(f"{cache.reason}\n", style="bold")
            text.append(f"{cache.hint}\n")
            text.append(clean(cache.path), style=DIM)
        self.query_one("#cache-detail", Static).update(text)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """Grey out keys that do nothing on the current tab."""
        if not self.is_mounted:
            return True
        if action == "kill":
            return True if self.tabs.active == "procs" and self.proc_table.row_count else None
        if action == "delete":
            return True if self.tabs.active == "disk-hogs" and self.cache_table.row_count else None
        return True

    def action_switch_tab(self) -> None:
        self.tabs.active = "disk-hogs" if self.tabs.active == "procs" else "procs"

    @on(TabbedContent.TabActivated)
    def _tab_changed(self) -> None:
        on_procs = self.tabs.active == "procs"
        (self.proc_table if on_procs else self.cache_table).focus()
        self.refresh_bindings()

    # -- processes --------------------------------------------------------- #

    def _sample(self) -> None:
        if not self.sampling:
            self.sampling = True
            self._sample_worker()

    @work(thread=True, group="sample")
    def _sample_worker(self) -> None:
        self.post_message(ProcsSampled(self.monitor.sample()))

    @on(ProcsSampled)
    def _procs_sampled(self, event: ProcsSampled) -> None:
        self.sampling = False
        self.samples += 1
        # Without CPU% the order is wrong, and the cursor would start on the wrong process.
        if self.samples >= 2:
            self.procs = event.procs
            self.proc_table.loading = False
            self._show_procs()

    def action_kill(self) -> None:
        if info := self._selected_proc():
            self._confirm_kill(info)

    @work
    async def _confirm_kill(self, info: ProcInfo) -> None:
        body = Text(info.summary() + "\n\n")
        body.append(f"PID {info.pid}  ·  {human_bytes(info.rss)} RAM  ·  up {human_duration(info.uptime)}\n")
        body.append(info.tool.hint, style=DIM)
        prefix = "DRY RUN: pretend to stop" if self.dry_run else "Stop"
        if await self.app.push_screen_wait(
            ConfirmScreen(f"{prefix} this process?", body, "Kill it", dry_run=self.dry_run)
        ):
            self._stop_worker(info, force=False)

    @work
    async def _confirm_force(self, info: ProcInfo) -> None:
        body = Text(f"{info.tool.label} (PID {info.pid}) ignored the polite request (SIGTERM).\n\n")
        body.append("Force kill (SIGKILL) ends it at once. It cannot save anything first.", style=WARN)
        if await self.app.push_screen_wait(
            ConfirmScreen("Still running. Force kill it?", body, "Force kill", dry_run=False)
        ):
            self._stop_worker(info, force=True)

    @work(thread=True, group="stop")
    def _stop_worker(self, info: ProcInfo, force: bool) -> None:
        result = stop_process(info, self.monitor.guard, force=force, dry_run=self.dry_run)
        self.post_message(ProcStopped(info, result, force))

    @on(ProcStopped)
    def _proc_stopped(self, event: ProcStopped) -> None:
        info, result = event.info, event.result
        what = f"{info.tool.label} (PID {info.pid})"
        if result.status is StopStatus.STOPPED:
            self.killed += 1
            self.ram_freed += result.freed
            self._refresh_totals()
            verb = "Would have killed" if self.dry_run else "Killed"
            self._toast(f"{verb} {what}, {human_bytes(result.freed)} RAM freed")
            if self.dry_run:
                self.simulated.add(info.key)
        elif result.status is StopStatus.ALREADY_GONE:
            self._toast(f"{what} had already exited")
        elif result.status is StopStatus.REFUSED:
            self._toast(f"Did not touch {what}: {result.reason}", bad=True)
            return
        elif event.forced:
            self._toast(f"{what} survived SIGKILL. It is probably stuck waiting on a disk.", bad=True)
            return
        else:
            self._confirm_force(info)
            return
        self.procs = [other for other in self.procs if other.key != info.key]
        self._show_procs()

    # -- caches ------------------------------------------------------------ #

    def _start_scan(self) -> None:
        self.scan_id += 1
        self.caches.clear()
        self.auto_selected = selected_key(self.cache_table)
        self.scanning = True
        self.folders_seen = 0
        self.cache_table.loading = True
        self._refresh_cache_status()
        self._scan_worker(self.scan_id)
        self._docker_worker()

    @work(thread=True, group="scan", exclusive=True)
    def _scan_worker(self, scan_id: int) -> None:
        worker = get_current_worker()
        started = time.monotonic()

        def count_folder() -> None:
            if scan_id == self.scan_id:
                self.folders_seen += 1

        for cache in scan(self.root, cancelled=lambda: worker.is_cancelled, on_folder=count_folder):
            self.post_message(CacheFound(scan_id, cache))
        if not worker.is_cancelled:
            self.post_message(ScanFinished(scan_id, time.monotonic() - started))

    @work(thread=True, group="docker", exclusive=True)
    def _docker_worker(self) -> None:
        worker = get_current_worker()
        usage = docker_usage(cancelled=lambda: worker.is_cancelled)
        if not worker.is_cancelled:
            self.post_message(DockerChecked(usage))

    @on(CacheFound)
    def _cache_found(self, event: CacheFound) -> None:
        if event.scan_id == self.scan_id:
            self.caches[event.cache.path] = event.cache
            self.caches_changed = True

    def _flush_caches(self) -> None:
        """Show scan results in batches; redrawing for every single find would stutter."""
        if self.caches_changed:
            self.caches_changed = False
            self._show_scan_results()

    def _show_scan_results(self) -> None:
        """Keep the biggest folder selected while results stream in, until the user picks a row."""
        table = self.cache_table
        untouched_by_user = selected_key(table) == self.auto_selected
        table.loading = False
        self._show_caches()
        if untouched_by_user:
            table.move_cursor(row=0)
            self.auto_selected = selected_key(table)

    @on(ScanFinished)
    def _scan_finished(self, event: ScanFinished) -> None:
        if event.scan_id == self.scan_id:
            self.scanning = False
            self.scan_seconds = event.seconds
            self._show_scan_results()

    @on(DockerChecked)
    def _docker_checked(self, event: DockerChecked) -> None:
        widget = self.query_one("#docker", Static)
        widget.display = event.usage is not None
        if event.usage:
            widget.update(Text(event.usage.summary(), no_wrap=True, overflow="ellipsis"))

    def action_delete(self) -> None:
        if self.deleting:
            self._toast("Still deleting the previous folder, one moment", bad=True)
        elif cache := self._selected_cache():
            self._confirm_delete(cache)

    @work
    async def _confirm_delete(self, cache: CacheDir) -> None:
        body = Text(clean(cache.path), style=f"bold {CYAN}", overflow="fold")
        body.append(f"\n\n{cache.reason}\n", style="bold not dim #e6edf3")
        body.append(cache.hint, style=DIM)
        project = cache.path.rsplit("/", 1)[0] + "/"
        users = [info for info in self.procs if (info.cwd + "/").startswith(project)]
        if users:
            names = ", ".join(f"{info.tool.label} (PID {info.pid})" for info in users[:2])
            body.append(f"\n\nIn use right now by {names}. Stop it first.", style=WARN)
        prefix = "DRY RUN: pretend to delete" if self.dry_run else "Delete"
        if await self.app.push_screen_wait(
            ConfirmScreen(
                f"{prefix} this folder ({human_bytes(cache.size)})?",
                body,
                "Delete it",
                dry_run=self.dry_run,
            )
        ):
            self.deleting = cache.path
            self._refresh_cache_status()
            self._delete_worker(cache)

    @work(thread=True, group="delete")
    def _delete_worker(self, cache: CacheDir) -> None:
        self.post_message(CacheDeleted(cache, delete(cache, self.root, dry_run=self.dry_run)))

    @on(CacheDeleted)
    def _cache_deleted(self, event: CacheDeleted) -> None:
        cache, result = event.cache, event.result
        self.deleting = None
        self.disk_freed += result.freed
        self._refresh_totals()
        where = clean(tilde(cache.path))
        if result.ok:
            verb = "Would have deleted" if self.dry_run else "Deleted"
            self._toast(f"{verb} {where}, {human_bytes(result.freed)} freed")
            if self.dry_run:
                self.simulated.add(cache.path)
            else:
                self.caches.pop(cache.path, None)
        else:
            self._toast(f"Could not delete {where}: {result.reason}", bad=True)
        self._show_caches()
        self._tick_stats()

    # -- everything else --------------------------------------------------- #

    def action_rescan(self) -> None:
        if self.deleting:
            self._toast("Still deleting the previous folder, one moment", bad=True)
            return
        self._sample()
        self._start_scan()

    def action_quit(self) -> None:
        if self.deleting:
            self._toast("Still deleting a folder, quit when it is done", bad=True)
        else:
            self.app.exit()

    def _toast(self, message: str, *, bad: bool = False) -> None:
        self.notify(message, severity="error" if bad else "information", markup=False)


def selected_key(table: DataTable[Text]) -> str | None:
    if not table.row_count or not table.is_valid_row_index(table.cursor_row):
        return None
    return table.ordered_rows[table.cursor_row].key.value


class FanLoudApp(App[None]):
    CSS_PATH = "app.tcss"
    TITLE = "why-fan-loud"
    ENABLE_COMMAND_PALETTE = False

    def __init__(self, root: str, *, dry_run: bool = False) -> None:
        super().__init__()
        self.root = root
        self.dry_run = dry_run

    def on_mount(self) -> None:
        self.register_theme(THEME)
        self.theme = THEME.name
        self.push_screen(MainScreen(self.root, dry_run=self.dry_run))
