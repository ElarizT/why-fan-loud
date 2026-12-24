"""The non-interactive `--scan` report."""

from __future__ import annotations

import sys
import time

import psutil
from rich.console import Console
from rich.table import Table
from rich.text import Text

from why_fan_loud.caches import CacheDir, by_size, scan
from why_fan_loud.docker import docker_usage
from why_fan_loud.processes import ProcessMonitor, ProcInfo, nothing_found
from why_fan_loud.system import read_stats, verdict
from why_fan_loud.text import clean, human_bytes, human_duration, tilde, untouched

MAX_ROWS = 15
PIPED_WIDTH = 120


def _process_table(procs: list[ProcInfo]) -> Table:
    table = Table(title="Dev processes", title_justify="left", title_style="bold", expand=True)
    table.add_column("What", ratio=1, no_wrap=True, overflow="ellipsis")
    for heading in ("PID", "Port", "RAM", "CPU", "Uptime"):
        table.add_column(heading, justify="right", no_wrap=True)
    for info in procs[:MAX_ROWS]:
        table.add_row(
            Text(info.summary()),
            str(info.pid),
            info.ports_text or "-",
            human_bytes(info.rss),
            f"{info.cpu:.0f}%",
            human_duration(info.uptime),
            style="red" if info.is_busy else None,
        )
    return table


def _cache_table(caches: list[CacheDir]) -> Table:
    table = Table(title="Dev caches", title_justify="left", title_style="bold", expand=True)
    table.add_column("Size", justify="right", no_wrap=True)
    table.add_column("Last change", no_wrap=True)
    table.add_column("Folder", ratio=1, overflow="fold")
    for cache in caches[:MAX_ROWS]:
        table.add_row(human_bytes(cache.size), untouched(cache.age), Text(clean(tilde(cache.path))))
    return table


def _more(total: int) -> str:
    return f"…and {total - MAX_ROWS} more" if total > MAX_ROWS else ""


def print_report(root: str) -> None:
    out = Console(highlight=False)
    if not out.is_terminal:
        out = Console(highlight=False, width=PIPED_WIDTH)
    err = Console(stderr=True)

    with err.status(f"Looking at your processes and scanning {tilde(root)}…"):
        monitor = ProcessMonitor()
        psutil.cpu_percent(None)
        monitor.sample()
        started = time.monotonic()
        caches = by_size(list(scan(root)))
        docker = docker_usage()
        time.sleep(max(1.0 - (time.monotonic() - started), 0))  # CPU% needs a second to settle
        procs = monitor.sample()
        stats = read_stats(root)

    severity, sentence = verdict(stats, procs)
    colour = {"good": "green", "warn": "yellow", "bad": "red"}[severity]
    out.print(
        f"CPU {stats.cpu:.0f}% | "
        f"RAM {human_bytes(stats.ram_used)} of {human_bytes(stats.ram_total)} | "
        f"Disk free {human_bytes(stats.disk_free)}"
    )
    out.print(Text("Why is your fan loud? ", style="bold").append(sentence, style=colour))
    out.print()

    if procs:
        out.print(_process_table(procs))
        if more := _more(len(procs)):
            out.print(more)
        ram = human_bytes(sum(info.rss for info in procs))
        out.print(f"{len(procs)} process{'' if len(procs) == 1 else 'es'} using {ram} RAM")
    else:
        out.print(nothing_found())
    out.print()

    if caches:
        out.print(_cache_table(caches))
        if more := _more(len(caches)):
            out.print(more)
        total = human_bytes(sum(cache.size for cache in caches))
        out.print(
            Text(
                f"{len(caches)} folder{'' if len(caches) == 1 else 's'} in "
                f"{clean(tilde(root))}, {total} you can get back"
            )
        )
    else:
        out.print(Text(f"Dev caches: none found in {clean(tilde(root))}"))
    if docker is not None:
        out.print()
        out.print(docker.summary())
