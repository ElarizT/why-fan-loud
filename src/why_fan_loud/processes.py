"""Find dev processes, describe them in plain English, and stop them safely."""

from __future__ import annotations

import os
import re
import signal
import sys
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from enum import Enum

import psutil

from why_fan_loud.text import clean, human_bytes, human_duration, shorten_path, tilde

HEAVY_RSS = 250 * 1024**2
HEAVY_CPU = 25.0


def nothing_found() -> str:
    """Why the process list is empty, without hiding that root sees nothing by design."""
    if os.getuid() == 0:
        return "You are root, and root's processes are never listed. Run this as your normal user."
    return "No dev processes running. Nothing to kill here."


# --------------------------------------------------------------------------- #
# Classification: which dev tool is this?
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class Tool:
    key: str
    label: str
    hint: str


_SERVER_HINT = "Dev server. Safe to stop; start it again with your usual dev command."
_BUILD_HINT = "Build tool. Stopping it cancels the build in progress."

# Matched against the program *and* the script, module or package it runs.
_SPECIFIC: tuple[tuple[re.Pattern[str], Tool], ...] = tuple(
    (re.compile(pattern), Tool(key, label, hint))
    for pattern, key, label, hint in (
        (
            r"(^|[-_/@.])mcp([-_/.]|$)|modelcontextprotocol",
            "mcp",
            "MCP server",
            "Tool server for an AI agent. The agent loses this tool until it reconnects.",
        ),
        (
            r"^claude$|claude-code",
            "claude",
            "Claude Code agent",
            "AI coding agent. It may be in the middle of a task, so check first.",
        ),
        (r"^vitest$", "vite", "Vitest run", "Test run. Safe to stop."),
        (r"^vite$", "vite", "Node/Vite server", _SERVER_HINT),
        (r"^next(-server)?$", "next", "Next.js server", _SERVER_HINT),
        (r"^(uvicorn|gunicorn|hypercorn)$", "uvicorn", "Uvicorn/ASGI server", _SERVER_HINT),
        # manage.py also runs migrate and friends, so the label stops at Django.
        (r"^manage$", "django", "Django", "Django project command. Check what it is doing first."),
        (r"^flask$", "flask", "Flask server", _SERVER_HINT),
        (r"^(pytest|py\.test)$", "pytest", "Pytest run", "Test run. Safe to stop."),
        (r"^(rails|puma)$", "ruby", "Rails/Puma server", _SERVER_HINT),
        (
            r"gradledaemon|^gradle",
            "java",
            "Gradle daemon",
            "Background build helper. Safe to stop; Gradle starts a new one when needed.",
        ),
    )
)

# Matched against the program only, so `node go.js` is Node and not Go.
_GENERIC: tuple[tuple[re.Pattern[str], Tool], ...] = tuple(
    (re.compile(pattern), Tool(key, label, hint))
    for pattern, key, label, hint in (
        (r"^(node|nodejs|npm|npx|pnpm|yarn|tsx|ts-node)[\d.]*$", "node", "Node", "Node.js program."),
        (r"^bunx?$", "bun", "Bun", "Bun program."),
        (r"^deno$", "deno", "Deno", "Deno program."),
        (r"^(python|pypy)w?[\d.]*t?$|^uvx?$", "python", "Python", "Python program."),
        (
            r"^docker|^com\.docker|^containerd",
            "docker",
            "Docker",
            "Part of Docker. Stopping it can take your containers down with it.",
        ),
        (r"^(cargo|rustc|rust-analyzer)$", "cargo", "Rust", _BUILD_HINT),
        (r"^(go|gopls)$", "go", "Go", _BUILD_HINT),
        (r"^java$", "java", "Java", "Java program."),
        (r"^(ruby|irb|bundle)[\d.]*$", "ruby", "Ruby", "Ruby program."),
    )
)

_RUNS_A_SCRIPT = re.compile(
    r"^(node|nodejs|bun|deno|(python|pypy)w?[\d.]*t?|ruby[\d.]*|java|tsx|ts-node)$"
)
_RUNS_A_PACKAGE = re.compile(r"^(npm|npx|pnpm|yarn|bunx|uvx?|bundle)$")
_SUBCOMMANDS = {"run", "exec", "x", "dlx", "tool", "task"}
_FLAGS_WITH_VALUE = {
    "-r", "--require", "--import", "--loader", "--experimental-loader", "--env-file",
    "-W", "-X", "-cp", "-classpath", "--class-path", "--module-path", "-I",
    "-p", "--package", "--with", "--python", "--project", "--directory", "--from",
    "--config", "-c",
}  # fmt: skip
_SCRIPT_SUFFIX = re.compile(r"\.(js|mjs|cjs|ts|mts|tsx|py|rb|jar)$")


def _split_title(cmdline: Sequence[str]) -> list[str]:
    """Undo process titles: Node reports `next-server (v15)` as a single argument."""
    argv = [arg for arg in cmdline if arg]
    if len(argv) == 1 and " " in argv[0] and not argv[0].startswith("/"):
        return argv[0].split()
    return argv


def _program(argv: Sequence[str], name: str) -> str:
    base = os.path.basename(argv[0]) if argv else name
    return base.lstrip("-").removesuffix(":").lower()


def _script(argv: Sequence[str], program: str) -> str | None:
    """The script, module or package an interpreter runs, or None.

    Only this one argument counts. Looking at every argument would turn
    `python app.py --notes ~/mcp` into an MCP server.
    """
    runs_package = bool(_RUNS_A_PACKAGE.match(program))
    if not runs_package and not _RUNS_A_SCRIPT.match(program):
        return None
    args = iter(argv[1:])
    for arg in args:
        if arg in ("-m", "-jar"):
            return next(args, None)
        if arg == "-c" and not runs_package:
            return "-c"
        if arg in _FLAGS_WITH_VALUE:
            next(args, None)
            continue
        if arg.startswith("-"):
            continue
        if arg in _SUBCOMMANDS and (runs_package or program in ("bun", "deno")):
            continue
        return arg
    return None


def _script_name(script: str) -> str:
    """'…/node_modules/vite/bin/vite.js' -> 'vite', '/srv/app.py' -> 'app'."""
    if "node_modules/" in script:
        parts = script.rsplit("node_modules/", 1)[1].split("/")
        if parts[0] == ".bin" and len(parts) > 1:
            return parts[1].lower()
        return "/".join(parts[:2] if parts[0].startswith("@") else parts[:1]).lower()
    if script.startswith("@"):  # npx @scope/package@1.2.3
        return re.sub(r"(?<=.)@[^/]*$", "", script).lower()
    return _SCRIPT_SUFFIX.sub("", os.path.basename(script)).lower()


def classify(name: str, cmdline: Sequence[str]) -> Tool | None:
    """Return the dev tool this process belongs to, or None for everything else."""
    argv = _split_title(cmdline)
    program = _program(argv, name)
    script = _script(argv, program)
    names = [program] + ([_script_name(script)] if script else [])

    # Case matters: the app is Claude.app/…/Claude, but the Claude Code sessions it starts
    # are claude.app/…/claude, and those may be in the middle of a task.
    if argv and argv[0].endswith(".app/Contents/MacOS/Claude"):
        return Tool("claude", "Claude desktop app", "The Claude app itself. Quit it from its menu.")

    for pattern, tool in _SPECIFIC:
        for candidate in names:
            if pattern.search(candidate):
                if tool.key == "mcp" and script:
                    return Tool(tool.key, f"MCP server ({clean(names[-1])})", tool.hint)
                return tool

    for pattern, tool in _GENERIC:
        if pattern.search(program):
            return Tool(tool.key, _generic_label(tool, argv, program, script), tool.hint)

    if argv and re.search(r"/target/(debug|release)/[^/]+$", argv[0]):
        return Tool("cargo", f"Rust program {clean(program)}", "A program you built with Cargo.")
    if argv and "/go-build" in argv[0]:
        return Tool("go", f"Go program {clean(program)}", "A program started by `go run`.")
    return None


def _generic_label(tool: Tool, argv: Sequence[str], program: str, script: str | None) -> str:
    if script == "-c" and any("multiprocessing" in arg for arg in argv):
        return "Python worker"
    if script == "-c":
        return f"{tool.label} one-liner"
    if _RUNS_A_PACKAGE.match(program):
        run = "run " if script and "run" in argv[1:3] and script != "run" else ""
        return clean(f"{program} {run}{script or ''}".strip())
    if script:
        return f"{tool.label} script {clean(os.path.basename(script))}"
    if tool.key in ("cargo", "go") and len(argv) > 1 and not argv[1].startswith("-"):
        return clean(f"{program} {argv[1]}")
    if program != tool.key:
        return f"{tool.label} ({clean(program)})"
    return tool.label


# --------------------------------------------------------------------------- #
# Safety: what must never be listed or stopped
# --------------------------------------------------------------------------- #

_SYSTEM_NAMES = frozenset({
    # Linux session and desktop
    "init", "systemd", "(sd-pam)", "dbus-daemon", "dbus-broker", "sshd", "sshd-session", "login",
    "xorg", "xwayland", "gnome-shell", "gnome-session-binary", "kwin_x11", "kwin_wayland",
    "plasmashell", "sway", "hyprland", "pipewire", "pipewire-pulse", "pulseaudio", "wireplumber",
    # macOS
    "launchd", "loginwindow", "windowserver", "finder", "dock", "systemuiserver", "controlcenter",
    "windowmanager",
})  # fmt: skip

# Always off limits: inside tmux or screen the terminal window is not our ancestor,
# so there is no way to tell which one is "the current terminal".
_TERMINALS = frozenset({
    "terminal", "iterm2", "iterm", "ghostty", "kitty", "alacritty", "wezterm", "wezterm-gui",
    "warp", "stable", "hyper", "tabby", "rio", "xterm", "urxvt", "st", "foot", "konsole",
    "gnome-terminal-server", "gnome-terminal-", "ptyxis", "kgx", "tilix", "terminator",
    "xfce4-terminal", "tmux", "tmux: server", "tmux: client", "screen", "zellij",
})  # fmt: skip

# Editors with a built-in terminal: killing a sibling window process kills the terminal too.
_EDITOR_HOSTS = frozenset({"code", "code-insiders", "codium", "cursor", "windsurf", "zed", "zed-editor"})

_MAC_SYSTEM_PATHS = ("/System/", "/usr/libexec/", "/usr/sbin/", "/sbin/")


def _app_bundle(exe: str) -> str | None:
    """'/Applications/Code.app/Contents/…' -> '/Applications/Code.app/'."""
    head, found, _ = exe.partition(".app/")
    return head + found if found else None


@dataclass(frozen=True, slots=True)
class Guard:
    """Decides which processes are off limits. Checked when listing and again before a kill."""

    uid: int
    own_pid: int
    ancestors: frozenset[int]
    host_exes: frozenset[str] = frozenset()

    @classmethod
    def for_this_process(cls) -> Guard:
        me = psutil.Process()
        ancestors: set[int] = set()
        host_exes: set[str] = set()
        try:
            for parent in me.parents():
                ancestors.add(parent.pid)
                try:
                    exe = parent.exe()
                except psutil.Error:
                    continue
                if bundle := _app_bundle(exe):
                    host_exes.add(bundle)
                elif os.path.basename(exe).lower() in _EDITOR_HOSTS:
                    host_exes.add(exe)
        except psutil.Error:
            pass
        ancestors.add(os.getppid())
        return cls(os.getuid(), me.pid, frozenset(ancestors), frozenset(host_exes))

    def refusal(
        self,
        pid: int,
        uids: Iterable[int],
        name: str,
        exe: str = "",
        cmdline: Sequence[str] = (),
    ) -> str | None:
        """Why this process must not be touched, or None if it is fair game."""
        uids = tuple(uids)
        if pid <= 1:
            return "PID 1 keeps the whole system running"
        # The first three arguments cover `why-fan-loud`, `uv run …` and `python -m …`.
        if pid == self.own_pid or any(
            os.path.basename(arg) in ("why-fan-loud", "why_fan_loud") for arg in cmdline[:3]
        ):
            return "that is why-fan-loud itself"
        if pid in self.ancestors:
            return "why-fan-loud is running inside it (your current terminal)"
        if not uids or 0 in uids:
            return "it belongs to root"
        if any(uid != self.uid for uid in uids):
            return "it belongs to another user"
        lowered = name.lower()
        if lowered in _SYSTEM_NAMES:
            return "it is part of the operating system"
        if lowered in _TERMINALS:
            return "it is a terminal"
        if exe:
            if any(exe == host or (host.endswith("/") and exe.startswith(host)) for host in self.host_exes):
                return "it is part of the app your current terminal runs in"
            if sys.platform == "darwin" and exe.startswith(_MAC_SYSTEM_PATHS):
                return "it is part of the operating system"
        return None

    def refusal_for(self, proc: psutil.Process) -> str | None:
        """Same check against the live process. Raises psutil.NoSuchProcess if it is gone."""
        try:
            uids = proc.uids()
            name = proc.name()
        except psutil.AccessDenied:
            return "the system will not let you inspect it"
        return self.refusal(proc.pid, uids, name, _quiet(proc.exe, ""), _quiet(proc.cmdline, []))


def _quiet(getter, default):
    """Read an optional detail; a permission error means we simply do not know it."""
    try:
        return getter()
    except psutil.AccessDenied:
        return default


# --------------------------------------------------------------------------- #
# Sampling
# --------------------------------------------------------------------------- #


def describe_activity(cpu: float, cpu_seconds: float, uptime: float) -> str:
    """Busy, quiet or idle.

    No OS records when a process last did something, so "idle 2d" means: it is doing
    nothing now and has used under 0.5% CPU on average since it started 2 days ago.
    """
    if cpu >= 5:
        return f"busy, {cpu:.0f}% CPU"
    if cpu < 1 and uptime > 0 and cpu_seconds / uptime < 0.005:
        return f"idle {human_duration(uptime)}"
    return f"quiet now, up {human_duration(uptime)}"


@dataclass(frozen=True, slots=True)
class ProcInfo:
    pid: int
    create_time: float
    name: str
    tool: Tool
    is_dev: bool
    rss: int
    cpu: float
    cpu_seconds: float
    uptime: float
    ports: tuple[int, ...] = ()
    cwd: str = ""
    command: str = ""
    handle: psutil.Process | None = field(default=None, compare=False, repr=False)

    @property
    def key(self) -> str:
        return f"{self.pid}-{self.create_time}"

    @property
    def activity(self) -> str:
        return describe_activity(self.cpu, self.cpu_seconds, self.uptime)

    @property
    def is_busy(self) -> bool:
        return self.cpu >= HEAVY_CPU

    @property
    def ports_text(self) -> str:
        return " ".join(f":{port}" for port in self.ports)

    def summary(self, width: int | None = None) -> str:
        """'Node/Vite server on :5173 in ~/code/foo · idle 2d', shortened to fit `width`."""
        head = self.tool.label
        if self.ports:
            head += f" on {' '.join(f':{port}' for port in self.ports[:2])}"
        tail = f" · {self.activity}"
        # macOS starts sandboxed apps in a private folder that says nothing about a project.
        hidden = self.cwd in ("", "/") or "/Library/Containers/" in self.cwd
        where = "" if hidden else clean(tilde(self.cwd))
        if not where:
            text = head + tail
        else:
            text = f"{head} in {where}{tail}"
            if width is not None and len(text) > width:
                room = width - len(head) - len(" in ") - len(tail)
                text = f"{head} in {shorten_path(where, room)}{tail}" if room >= 6 else head + tail
        if width is not None and len(text) > width:
            text = text[: max(width - 1, 0)] + "…"
        return text


class ProcessMonitor:
    """Samples the process table. CPU% needs two samples, so the first one reads 0."""

    def __init__(self, guard: Guard | None = None) -> None:
        self.guard = guard or Guard.for_this_process()

    def sample(self) -> list[ProcInfo]:
        found = []
        for proc in psutil.process_iter():
            try:
                info = self._inspect(proc)
            except psutil.Error:
                continue
            if info is not None:
                found.append(info)
        ports = _listening_ports(found)
        found = [replace(info, ports=tuple(sorted(ports.get(info.pid, ())))) for info in found]
        return by_impact(found)

    def _inspect(self, proc: psutil.Process) -> ProcInfo | None:
        with proc.oneshot():
            if self.guard.uid not in proc.uids() or not proc.is_running():
                return None
            if proc.status() == psutil.STATUS_ZOMBIE:  # already dead, holds no memory
                return None
            if self.guard.refusal_for(proc):
                return None
            name = proc.name()
            cmdline = _quiet(proc.cmdline, [])
            rss = _quiet(lambda: proc.memory_info().rss, 0)
            cpu = _quiet(lambda: proc.cpu_percent(None), 0.0)
            if proc.ppid() == os.getpid() and name in ("docker", "git"):
                return None  # our own short-lived helpers
            tool = classify(name, cmdline)
            is_dev = tool is not None
            if tool is None:
                if rss <= HEAVY_RSS and cpu <= HEAVY_CPU:
                    return None
                tool = Tool(
                    "heavy",
                    clean(name),
                    f"Not a dev tool, but it is using {human_bytes(rss)} RAM and {cpu:.0f}% CPU. "
                    "Save your work in it first.",
                )
            times = _quiet(proc.cpu_times, None)
            return ProcInfo(
                pid=proc.pid,
                create_time=proc.create_time(),
                name=clean(name),
                tool=tool,
                is_dev=is_dev,
                rss=rss,
                cpu=cpu,
                cpu_seconds=times.user + times.system if times else 0.0,
                uptime=max(time.time() - proc.create_time(), 0.0),
                cwd=_quiet(proc.cwd, "") or "",
                command=clean(" ".join(cmdline)),
                handle=proc,
            )


def by_impact(infos: Iterable[ProcInfo]) -> list[ProcInfo]:
    """Busy processes first, hottest on top; then dev tools by RAM; then other apps by RAM."""
    return sorted(
        infos,
        key=lambda info: (
            not info.is_busy,
            -info.cpu if info.is_busy else 0,
            not info.is_dev and not info.is_busy,
            -info.rss,
            info.pid,
        ),
    )


def _listening_ports(infos: Sequence[ProcInfo]) -> dict[int, set[int]]:
    """TCP ports each process listens on. macOS only answers per process, Linux in one go."""
    ports: dict[int, set[int]] = {}
    if sys.platform.startswith("linux"):
        try:
            for conn in psutil.net_connections("tcp"):
                if conn.pid and conn.status == psutil.CONN_LISTEN:
                    ports.setdefault(conn.pid, set()).add(conn.laddr.port)
            return ports
        except (psutil.Error, OSError):
            pass
    for info in infos:
        if info.handle is None:
            continue
        try:
            for conn in info.handle.net_connections("tcp"):
                if conn.status == psutil.CONN_LISTEN:
                    ports.setdefault(info.pid, set()).add(conn.laddr.port)
        except (psutil.Error, OSError):
            continue
    return ports


# --------------------------------------------------------------------------- #
# Stopping
# --------------------------------------------------------------------------- #


class StopStatus(Enum):
    STOPPED = "stopped"
    STILL_RUNNING = "still running"
    ALREADY_GONE = "already gone"
    REFUSED = "refused"


@dataclass(frozen=True, slots=True)
class StopResult:
    status: StopStatus
    freed: int = 0
    reason: str = ""


def stop_process(
    info: ProcInfo,
    guard: Guard,
    *,
    force: bool = False,
    dry_run: bool = False,
    timeout: float = 3.0,
) -> StopResult:
    """Send SIGTERM (or SIGKILL with `force`) and wait for the process to go away.

    The guard runs again here, against the live process, so a recycled PID or a stale
    table row can never hit the wrong target.
    """
    proc = info.handle
    if proc is None:
        return StopResult(StopStatus.REFUSED, reason="it was never inspected")
    try:
        if not proc.is_running():  # also False when the PID now belongs to someone else
            return StopResult(StopStatus.ALREADY_GONE)
        if reason := guard.refusal_for(proc):
            return StopResult(StopStatus.REFUSED, reason=reason)
        rss = proc.memory_info().rss
        if dry_run:
            return StopResult(StopStatus.STOPPED, freed=rss)
        proc.send_signal(signal.SIGKILL if force else signal.SIGTERM)
    except psutil.NoSuchProcess:
        return StopResult(StopStatus.ALREADY_GONE)
    except psutil.AccessDenied:
        return StopResult(StopStatus.REFUSED, reason="the system denied permission")

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _is_gone(proc):
            return StopResult(StopStatus.STOPPED, freed=rss)
        time.sleep(0.05)
    return StopResult(StopStatus.STILL_RUNNING)


def _is_gone(proc: psutil.Process) -> bool:
    try:
        # A zombie has exited and released its memory; its parent just has not noticed yet.
        return not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True
