"""System-wide numbers and the one-line answer to "why is my fan loud?"."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import psutil

from why_fan_loud.processes import ProcInfo
from why_fan_loud.text import human_bytes


@dataclass(frozen=True, slots=True)
class SystemStats:
    cpu: float
    ram_used: int
    ram_total: int
    disk_free: int
    disk_total: int

    @property
    def ram_fraction(self) -> float:
        return self.ram_used / self.ram_total if self.ram_total else 0.0

    @property
    def disk_used_fraction(self) -> float:
        return 1 - self.disk_free / self.disk_total if self.disk_total else 0.0


def read_stats(path: str) -> SystemStats:
    """CPU% covers the time since the previous call, so the very first value is 0."""
    memory = psutil.virtual_memory()
    disk = psutil.disk_usage(path)
    return SystemStats(
        cpu=psutil.cpu_percent(None),
        ram_used=memory.total - memory.available,
        ram_total=memory.total,
        disk_free=disk.free,
        disk_total=disk.total,
    )


def verdict(stats: SystemStats, procs: Sequence[ProcInfo]) -> tuple[str, str]:
    """(severity, sentence) where severity is 'good', 'warn' or 'bad'."""
    hottest = max(procs, key=lambda info: info.cpu, default=None)
    if hottest is not None and hottest.is_busy:
        severity = "bad" if hottest.cpu >= 80 else "warn"
        return severity, (
            f"{hottest.tool.label} (PID {hottest.pid}) is using {hottest.cpu:.0f}% of a CPU core"
        )
    if stats.cpu >= 60:
        return "warn", "CPU is busy, but not with anything of yours that is safe to stop"
    if stats.ram_fraction >= 0.85:
        text = f"RAM is {stats.ram_fraction:.0%} full"
        if procs:
            biggest = max(procs, key=lambda info: info.rss)
            text += f"; {biggest.tool.label} (PID {biggest.pid}) holds {human_bytes(biggest.rss)}"
        return "warn", text
    if stats.disk_used_fraction >= 0.95:
        return "warn", f"CPU is calm, but only {human_bytes(stats.disk_free)} of disk is left"
    return "good", "It should not be. CPU and RAM look calm right now"
