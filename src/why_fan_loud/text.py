"""Small helpers that turn numbers and paths into words."""

from __future__ import annotations

import os

MINUTE = 60
HOUR = 60 * MINUTE
DAY = 24 * HOUR


def human_bytes(count: float) -> str:
    """1536 -> '1.5 KB'. Uses 1024-based units, like `du -h` and `htop`."""
    size = float(max(count, 0))
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 and not (unit != "B" and round(size) >= 1024):
            break
        size /= 1024
    else:
        unit = "TB"
    if unit in ("GB", "TB") or (size < 10 and unit != "B" and size != int(size)):
        return f"{size:.1f} {unit}"
    return f"{size:.0f} {unit}"


def human_duration(seconds: float) -> str:
    """Compact duration for table cells: '45s', '12m', '5h', '2d'."""
    seconds = max(seconds, 0)
    if seconds < MINUTE:
        return f"{int(seconds)}s"
    if seconds < HOUR:
        return f"{int(seconds // MINUTE)}m"
    if seconds < DAY:
        return f"{int(seconds // HOUR)}h"
    return f"{int(seconds // DAY)}d"


def untouched(seconds: float) -> str:
    """How long ago something changed: 'touched today', 'untouched 47 days'."""
    days = int(max(seconds, 0) // DAY)
    if days == 0:
        return "touched today"
    return f"untouched {days} day{'' if days == 1 else 's'}"


def clean(text: str) -> str:
    """Make a process name or path safe to print: no control or undecodable bytes."""
    return "".join(c if c.isprintable() else "\N{REPLACEMENT CHARACTER}" for c in text)


def tilde(path: str) -> str:
    """Shorten the home directory to '~'."""
    home = os.path.expanduser("~")
    if path == home:
        return "~"
    if home != "/" and path.startswith(home + os.sep):
        return "~" + path[len(home) :]
    return path


def shorten_path(path: str, width: int) -> str:
    """Drop leading folders until the path fits: '~/code/work/shop' -> '…/work/shop'."""
    if len(path) <= width:
        return path
    parts = path.split(os.sep)
    for start in range(1, len(parts)):
        candidate = "…" + os.sep + os.sep.join(parts[start:])
        if len(candidate) <= width:
            return candidate
    return "…" + path[-(width - 1) :] if width > 1 else "…"
