# Contributing

Small fixes are welcome without asking first. For anything bigger, open an issue so nobody builds the same thing twice.

New here? Pick a [good first issue](https://github.com/ElarizT/why-fan-loud/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22). Each one names the file to change and what "done" looks like.

## Set up

```sh
git clone https://github.com/ElarizT/why-fan-loud
cd why-fan-loud
uv run pytest
uv run why-fan-loud --dry-run
```

`--dry-run` simulates every kill and delete, so use it while you work on the app. Run the tests as a normal user, not root.

## Where things are

| File | What it does |
| --- | --- |
| `processes.py` | Names dev processes, decides what is off limits, stops them |
| `caches.py` | Finds, measures and deletes cache folders |
| `docker.py` | Reads Docker's reclaimable space |
| `system.py` | CPU, RAM and disk numbers, and the "Why is your fan loud?" line |
| `app.py`, `app.tcss` | The interactive app |
| `report.py` | `--scan` output |

They are all in `src/why_fan_loud/`.

## Two easy ways to help

**Teach it a tool.** Add a line to `_SPECIFIC` or `_GENERIC` in `processes.py`, and a real command line to the tests in `tests/test_processes.py`.

**Teach it a cache folder.** Add the name and how to get it back to `ARTIFACTS` in `caches.py`. If the name is also an ordinary folder name, as `build` is, add the project files that must sit next to it to `_MANIFESTS`. Then add a test in `tests/test_caches.py`.

## Rules that keep people's machines safe

- Anything that kills or deletes needs a confirmation and must respect `--dry-run`.
- Safety checks run when listing and again right before acting. Keep both.
- If you are unsure whether something is junk, leave it out. Missing a folder is fine. Deleting the wrong one is not.
- No network calls and no telemetry.

Changes to a safety check need a test that fails without the change.
