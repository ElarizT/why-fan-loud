"""Ask the local Docker CLI how much disk space it could give back. Read-only."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass

from why_fan_loud.text import human_bytes

_UNITS = {"b": 1, "kb": 10**3, "mb": 10**6, "gb": 10**9, "tb": 10**12}
_SIZE = re.compile(r"([\d.]+)\s*([kmgt]?b)", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class DockerUsage:
    images: int = 0
    containers: int = 0
    build_cache: int = 0
    volumes: int = 0

    @property
    def reclaimable(self) -> int:
        """What `docker system prune -a` frees. Volumes are not part of that."""
        return self.images + self.containers + self.build_cache

    def summary(self) -> str:
        if not self.reclaimable and not self.volumes:
            return "Docker: nothing to reclaim"
        parts = [
            f"{label} {human_bytes(size)}"
            for label, size in (
                ("images", self.images),
                ("stopped containers", self.containers),
                ("build cache", self.build_cache),
            )
            if size
        ]
        text = f"Docker could give back {human_bytes(self.reclaimable)}"
        if parts:
            text += f" ({', '.join(parts)}). Run: docker system prune -a"
        if self.volumes:
            text += f" · unused volumes: {human_bytes(self.volumes)}, may hold databases"
        return text


def parse_size(text: str) -> int:
    """'1.234GB (56%)' -> 1234000000"""
    match = _SIZE.search(text)
    return round(float(match[1]) * _UNITS[match[2].lower()]) if match else 0


def parse_system_df(output: str) -> DockerUsage:
    """Parse `docker system df --format '{{json .}}'` (one JSON object per line)."""
    sizes: dict[str, int] = {}
    for line in output.splitlines():
        try:
            row = json.loads(line)
            sizes[str(row["Type"]).lower()] = parse_size(str(row["Reclaimable"]))
        except (ValueError, KeyError, TypeError):
            continue
    return DockerUsage(
        images=sizes.get("images", 0),
        containers=sizes.get("containers", 0),
        build_cache=sizes.get("build cache", 0),
        volumes=sizes.get("local volumes", 0),
    )


def docker_usage(
    *, cancelled: Callable[[], bool] = lambda: False, timeout: float = 20.0
) -> DockerUsage | None:
    """None when Docker is not installed, not running or too slow to answer."""
    docker = shutil.which("docker")
    if docker is None:
        return None
    try:
        process = subprocess.Popen(
            [docker, "system", "df", "--format", "{{json .}}"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except OSError:
        return None
    with process:
        deadline = time.monotonic() + timeout
        while process.poll() is None:
            if cancelled() or time.monotonic() > deadline:
                process.kill()
                return None
            time.sleep(0.05)
        output = process.stdout.read() if process.stdout else ""
    return parse_system_df(output) if process.returncode == 0 else None
