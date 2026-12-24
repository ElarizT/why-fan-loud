# why-fan-loud

[![CI](https://github.com/ElarizT/why-fan-loud/actions/workflows/ci.yml/badge.svg)](https://github.com/ElarizT/why-fan-loud/actions/workflows/ci.yml)

Your laptop sounds like a hair dryer. This terminal app tells you which dev junk is to blame, in plain English, and lets you clean it up with one key.

![Killing a runaway pytest, then deleting an old node_modules folder](https://raw.githubusercontent.com/ElarizT/why-fan-loud/main/docs/demo.gif)

## Try it

With [uv](https://docs.astral.sh/uv/), nothing to install or clone:

```sh
uvx --from git+https://github.com/ElarizT/why-fan-loud why-fan-loud --dry-run
```

`--dry-run` is practice mode: kills and deletes are only simulated. Drop it when you trust the app.

To keep it, use `uv tool install git+https://github.com/ElarizT/why-fan-loud`, or `pipx install` with the same address. You need Python 3.11 or newer, on macOS or Linux.

| Command | What it does |
| --- | --- |
| `why-fan-loud` | Open the app and scan your home folder |
| `why-fan-loud --path ~/code` | Scan one workspace instead |
| `why-fan-loud --dry-run` | Practice mode: kills and deletes are simulated |
| `why-fan-loud --scan` | Print a summary table and exit |

## Keys

| Key | Action |
| --- | --- |
| `k` | Kill the selected process |
| `d` | Delete the selected folder |
| `r` | Rescan |
| `Tab` | Switch between processes and disk |
| `q` | Quit |

The mouse works too: click rows, tabs, buttons and the hints at the bottom.

## What it finds

**Dev processes.** Node, Vite, Next.js, Bun, Deno, Python, Uvicorn, pytest, MCP servers, Claude Code, Docker, Cargo, Go, Java and Ruby, plus anything of yours that uses more than 250 MB RAM or 25% of a CPU core. Browsers and other apps come last, unless they are the busy ones. Each one gets a sentence, such as `Node/Vite server on :5173 in ~/code/foo · idle 2d`.

**Disk hogs.** `node_modules`, `.venv`, `venv`, `target`, `.next`, `dist`, `build`, `__pycache__`, `.pytest_cache` and `.ruff_cache`, biggest first, with their age: `1.4 GB · untouched 47 days`. If Docker is running, you also see how much space it could give back. Docker is only reported on, never cleaned.

**A running score.** `Killed: 3 | RAM freed: 412 MB | Disk freed: 2.1 GB`

## What it will not touch

Every kill and delete asks first, and every check runs again right before it acts.

- **Processes:** never PID 1, anything owned by root or another user, parts of the operating system, terminals, the app your terminal runs in, or why-fan-loud itself. It sends `SIGTERM`, and offers `SIGKILL` only if the process ignores that.
- **Folders:** only the names above, only inside the folder you scan, and never through a symlink. `build`, `dist` and `target` must sit next to a project file such as `package.json` or `Cargo.toml`, and are skipped if they hold files committed to git.
- **Installed tools:** hidden folders such as `~/.nvm` and `~/.vscode` are not searched, because deleting a `node_modules` in there would break the tool.

No telemetry and no network calls. It only asks your local `docker` and `git` commands.

## How it compares

- **Activity Monitor, `htop`, `btop`** show every process on the machine. This shows only your own dev tools and heavy programs, and says what each one is, which port it holds and which project it belongs to.
- **[npkill](https://www.npmjs.com/package/npkill)** is a great disk cleaner, with more folder types and multi-select. It does not look at running processes. If disk space is all you need, use npkill.

## Good to know

- **"Idle" is an estimate.** No operating system records when a process last did something. `idle 2d` means it is doing nothing now and has averaged under 0.5% CPU since it started two days ago.
- **Sizes are what you get back.** pnpm and uv hard-link files from a shared store. Those files are left out, because deleting the folder would not free them. On macOS, files cloned by APFS cannot be told apart, so the real gain there can be smaller.
- **Do not use `sudo`.** Processes owned by root are always refused, so running as root shows no processes at all.

## Contributing

Does it call your dev server just "Node", or miss a cache folder you know is junk? Both are usually a change of a few lines plus a test. [CONTRIBUTING.md](https://github.com/ElarizT/why-fan-loud/blob/main/CONTRIBUTING.md) shows where, and the [good first issues](https://github.com/ElarizT/why-fan-loud/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22) are ready to pick up.

If it quiets your fan, a star helps other people find it.

## License

[MIT](https://github.com/ElarizT/why-fan-loud/blob/main/LICENSE)
