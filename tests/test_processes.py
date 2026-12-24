import os
import signal
import subprocess
import sys
import time

import psutil
import pytest

from why_fan_loud.processes import (
    Guard,
    ProcessMonitor,
    ProcInfo,
    StopStatus,
    Tool,
    by_impact,
    classify,
    describe_activity,
    nothing_found,
    stop_process,
)

HOUR, DAY = 3600, 86400


@pytest.mark.parametrize(
    ("name", "cmdline", "key", "label"),
    [
        ("node", ["node", "/a/node_modules/.bin/vite"], "vite", "Node/Vite server"),
        ("node", ["node", "/a/node_modules/vite/bin/vite.js", "--host"], "vite", "Node/Vite server"),
        ("MainThread", ["node", "--inspect", "server.js"], "node", "Node script server.js"),
        ("next-server (v15.1.0)", ["next-server (v15.1.0)"], "next", "Next.js server"),
        ("npm run dev", ["npm run dev"], "node", "npm run dev"),
        ("bun", ["bun", "run", "index.ts"], "bun", "Bun script index.ts"),
        ("deno", ["deno", "run", "-A", "main.ts"], "deno", "Deno script main.ts"),
        ("python3.12", ["python3.12", "app.py"], "python", "Python script app.py"),
        ("Python", ["/opt/homebrew/Python.app/Contents/MacOS/Python", "x.py"], "python", "Python script x.py"),
        ("uvicorn", ["/v/bin/python", "/v/bin/uvicorn", "main:app"], "uvicorn", "Uvicorn/ASGI server"),
        ("python", ["python", "-m", "uvicorn", "main:app"], "uvicorn", "Uvicorn/ASGI server"),
        ("python", ["python", "manage.py", "runserver"], "django", "Django"),
        ("python", ["python", "manage.py", "migrate"], "django", "Django"),
        ("python", ["python", "-m", "flask", "run"], "flask", "Flask server"),
        ("flask", ["flask", "run"], "flask", "Flask server"),
        ("python", ["python", "-X", "dev", "-m", "pytest", "-q"], "pytest", "Pytest run"),
        ("node", ["npx", "-y", "@modelcontextprotocol/server-github"], "mcp", None),
        ("node", ["node", "/a/node_modules/@modelcontextprotocol/server-x/dist/index.js"], "mcp", None),
        ("uvx", ["uvx", "mcp-server-git"], "mcp", "MCP server (mcp-server-git)"),
        ("claude", ["claude", "--resume"], "claude", "Claude Code agent"),
        # The desktop app runs Claude Code sessions from a bundle that is also called claude.app.
        (
            "claude",
            ["/Users/me/Library/Application Support/Claude/claude-code/2.1.0/claude.app/Contents/MacOS/claude"],
            "claude",
            "Claude Code agent",
        ),
        ("Claude", ["/Applications/Claude.app/Contents/MacOS/Claude"], "claude", "Claude desktop app"),
        ("node", ["node", "/x/node_modules/@anthropic-ai/claude-code/cli.js"], "claude", "Claude Code agent"),
        ("com.docker.backend", ["/Applications/Docker.app/Contents/MacOS/com.docker.backend"], "docker", None),
        ("cargo", ["cargo", "build"], "cargo", "cargo build"),
        ("api", ["/home/me/api/target/debug/api"], "cargo", "Rust program api"),
        ("go", ["go", "run", "."], "go", "go run"),
        ("java", ["java", "-Xmx1g", "-jar", "app.jar"], "java", "Java script app.jar"),
        ("java", ["java", "-cp", "g.jar", "org.gradle.launcher.daemon.bootstrap.GradleDaemon"], "java", "Gradle daemon"),
        ("ruby", ["ruby", "worker.rb"], "ruby", "Ruby script worker.rb"),
        ("puma", ["puma 6.4.2 (tcp://localhost:3000) [shop]"], "ruby", "Rails/Puma server"),
    ],
)  # fmt: skip
def test_classify_dev_tools(name, cmdline, key, label):
    tool = classify(name, cmdline)
    assert tool is not None
    assert tool.key == key
    if label:
        assert tool.label == label


@pytest.mark.parametrize(
    ("name", "cmdline"),
    [
        ("firefox", ["/usr/lib/firefox/firefox"]),
        ("bash", ["-bash"]),
        ("vim", ["vim", "node.py"]),
        ("mongod", ["mongod", "--dbpath", "/data"]),  # contains "go"
        ("nodered-ish", ["/opt/nodered-ish"]),
        ("", []),
    ],
)
def test_classify_ignores_everything_else(name, cmdline):
    assert classify(name, cmdline) is None


def test_classify_ignores_arguments_and_folder_names():
    assert classify("python", ["python", "app.py", "--notes", "~/mcp"]).key == "python"
    assert classify("python", ["python", "/home/me/mcp-notes/app.py", "pytest"]).key == "python"
    assert classify("node", ["node", "go.js"]).key == "node"


def make_info(**changes):
    values = dict(
        pid=4242, create_time=1.0, name="node", tool=Tool("vite", "Node/Vite server", ""),
        is_dev=True, rss=1, cpu=0.0, cpu_seconds=3.0, uptime=2 * DAY + HOUR, ports=(5173,),
        cwd=os.path.expanduser("~/code/foo"),
    )  # fmt: skip
    return ProcInfo(**{**values, **changes})


def test_summary_reads_like_a_sentence():
    assert make_info().summary() == "Node/Vite server on :5173 in ~/code/foo · idle 2d"


def test_summary_shortens_the_path_before_anything_else():
    info = make_info(cwd=os.path.expanduser("~/code/clients/acme/website/frontend"))
    text = info.summary(width=52)
    assert len(text) <= 52
    assert text.startswith("Node/Vite server on :5173 in …/")
    assert text.endswith("frontend · idle 2d")
    assert len(info.summary(width=10)) == 10


def test_idle_needs_low_cpu_over_the_whole_lifetime():
    assert describe_activity(0, 3, 2 * DAY) == "idle 2d"
    assert describe_activity(0, 5 * HOUR, 2 * DAY) == "quiet now, up 2d"
    assert describe_activity(97.4, 5 * HOUR, 2 * DAY) == "busy, 97% CPU"


def test_order_is_hottest_first_then_biggest():
    infos = [
        make_info(pid=1001, cpu=0.0, rss=10),
        make_info(pid=1002, cpu=29.0, rss=900),
        make_info(pid=1003, cpu=99.0, rss=1),
        make_info(pid=1004, cpu=3.0, rss=500),
    ]
    assert [info.pid for info in by_impact(infos)] == [1003, 1002, 1004, 1001]


def test_other_apps_come_after_dev_tools_unless_they_are_busy():
    infos = [
        make_info(pid=1001, rss=900, is_dev=False),  # a browser using a lot of RAM
        make_info(pid=1002, rss=10),
        make_info(pid=1003, rss=1, cpu=80.0, is_dev=False),
    ]
    assert [info.pid for info in by_impact(infos)] == [1003, 1002, 1001]


def test_summary_leaves_out_macos_app_containers():
    info = make_info(cwd=os.path.expanduser("~/Library/Containers/com.docker.docker/Data"))
    assert info.summary() == "Node/Vite server on :5173 · idle 2d"


# -- safety guards ----------------------------------------------------------- #

ME = 501
guard = Guard(uid=ME, own_pid=100, ancestors=frozenset({90, 80}), host_exes=frozenset({"/Applications/Code.app/"}))


def test_guard_allows_a_normal_dev_process():
    assert guard.refusal(4242, (ME, ME, ME), "node", "/usr/bin/node", ["node", "x.js"]) is None


@pytest.mark.parametrize(
    ("pid", "uids", "name", "why"),
    [
        (0, (ME,) * 3, "node", "PID 1"),
        (1, (ME,) * 3, "node", "PID 1"),
        (100, (ME,) * 3, "python", "itself"),
        (90, (ME,) * 3, "zsh", "current terminal"),
        (80, (ME,) * 3, "node", "current terminal"),
        (4242, (0, 0, 0), "node", "root"),
        (4242, (ME, 0, 0), "node", "root"),  # setuid root
        (4242, (502,) * 3, "node", "another user"),
        (4242, (), "node", "root"),
        (4242, (ME,) * 3, "launchd", "operating system"),
        (4242, (ME,) * 3, "systemd", "operating system"),
        (4242, (ME,) * 3, "Finder", "operating system"),
        (4242, (ME,) * 3, "tmux: server", "terminal"),
        (4242, (ME,) * 3, "ghostty", "terminal"),
    ],
)
def test_guard_refuses(pid, uids, name, why):
    reason = guard.refusal(pid, uids, name)
    assert reason is not None and why in reason


def test_guard_refuses_root_even_when_run_as_root():
    root_guard = Guard(uid=0, own_pid=100, ancestors=frozenset())
    assert "root" in root_guard.refusal(4242, (0, 0, 0), "node")


def test_root_is_told_why_the_list_is_empty(monkeypatch):
    monkeypatch.setattr(os, "getuid", lambda: 0)
    assert "normal user" in nothing_found()
    monkeypatch.setattr(os, "getuid", lambda: ME)
    assert "No dev processes" in nothing_found()


@pytest.mark.parametrize(
    "cmdline",
    [
        ["/v/bin/python", "/v/bin/why-fan-loud"],
        ["python3", "-m", "why_fan_loud", "--scan"],
        ["uv", "run", "why-fan-loud"],
    ],
)
def test_guard_refuses_other_copies_of_itself(cmdline):
    assert "itself" in guard.refusal(4242, (ME,) * 3, "python", "/usr/bin/python3", cmdline)


def test_guard_refuses_the_editor_hosting_the_terminal():
    helper = "/Applications/Code.app/Contents/Frameworks/Code Helper.app/Contents/MacOS/Code Helper"
    assert "current terminal" in guard.refusal(4242, (ME,) * 3, "Code Helper", helper)


def test_live_guard_covers_this_process_and_its_parents():
    live = Guard.for_this_process()
    assert live.refusal_for(psutil.Process()) is not None
    for parent in psutil.Process().parents():
        assert live.refusal_for(parent) is not None
    assert live.refusal_for(psutil.Process(1)) is not None


# -- stopping real processes ------------------------------------------------- #

not_root = pytest.mark.skipif(os.getuid() == 0, reason="root processes are always refused")


def spawn(code):
    child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    child.stdout.readline()  # wait until it says it is ready
    return child


def info_for(pid):
    return next((info for info in ProcessMonitor().sample() if info.pid == pid), None)


@pytest.fixture
def sleeper():
    child = spawn("import time; print('ready', flush=True); time.sleep(60)")
    yield child
    child.kill()
    child.wait()
    child.stdout.close()


@pytest.fixture
def stubborn():
    child = spawn(
        "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN);"
        "print('ready', flush=True); time.sleep(60)"
    )
    yield child
    child.kill()
    child.wait()
    child.stdout.close()


@pytest.fixture
def listener():
    child = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import socket, time; s = socket.create_server(('127.0.0.1', 0));"
            "print(s.getsockname()[1], flush=True); time.sleep(60)",
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    yield child, int(child.stdout.readline())  # it prints the port once it is listening
    child.kill()
    child.wait()
    child.stdout.close()


@not_root
def test_shows_the_port_a_process_listens_on(listener):
    child, port = listener
    assert info_for(child.pid).ports == (port,)


@not_root
def test_stop_really_stops_and_counts_ram(sleeper):
    info = info_for(sleeper.pid)
    result = stop_process(info, Guard.for_this_process())
    assert result.status is StopStatus.STOPPED
    assert result.freed > 0
    assert sleeper.wait(timeout=5) == -signal.SIGTERM


@not_root
def test_dry_run_leaves_the_process_alone(sleeper):
    result = stop_process(info_for(sleeper.pid), Guard.for_this_process(), dry_run=True)
    assert result.status is StopStatus.STOPPED
    time.sleep(0.2)
    assert sleeper.poll() is None


@not_root
def test_sigkill_only_when_asked(stubborn):
    info = info_for(stubborn.pid)
    guard = Guard.for_this_process()
    assert stop_process(info, guard, timeout=0.5).status is StopStatus.STILL_RUNNING
    assert stubborn.poll() is None
    assert stop_process(info, guard, force=True).status is StopStatus.STOPPED
    assert stubborn.wait(timeout=5) == -signal.SIGKILL


@not_root
def test_stopping_twice_is_harmless(sleeper):
    info = info_for(sleeper.pid)
    sleeper.kill()
    sleeper.wait()
    assert stop_process(info, Guard.for_this_process()).status is StopStatus.ALREADY_GONE


def test_stop_checks_the_guard_again_and_never_signals_itself():
    me = psutil.Process()
    info = make_info(pid=me.pid, create_time=me.create_time(), handle=me)
    result = stop_process(info, Guard.for_this_process())
    assert result.status is StopStatus.REFUSED
    assert result.freed == 0


def test_monitor_never_lists_protected_processes():
    live = Guard.for_this_process()
    pids = {info.pid for info in ProcessMonitor().sample()}
    assert pids.isdisjoint({0, 1, os.getpid(), *live.ancestors})
    for pid in pids:
        assert 0 not in psutil.Process(pid).uids()
