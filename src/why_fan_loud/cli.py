"""Command line entry point."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence

from why_fan_loud import __version__
from why_fan_loud.caches import check_root


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="why-fan-loud",
        description="See in plain English what dev junk is eating your CPU, RAM and SSD, "
        "and clean it up in one keypress.",
    )
    parser.add_argument(
        "--path",
        default="~",
        metavar="<dir>",
        help="workspace folder to scan for dev caches (default: your home folder)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="simulate kills and deletes without touching anything",
    )
    parser.add_argument(
        "--scan",
        action="store_true",
        help="print a summary table and exit instead of opening the interactive UI",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        root = check_root(args.path)
    except ValueError as error:
        parser.error(str(error))

    if args.scan:
        from why_fan_loud.report import print_report

        try:
            print_report(root)
            sys.stdout.flush()
        except KeyboardInterrupt:
            return 130
        except BrokenPipeError:  # `why-fan-loud --scan | head`
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        parser.error("the interactive UI needs a terminal; use --scan to print a report instead")

    from why_fan_loud.app import FanLoudApp

    FanLoudApp(root, dry_run=args.dry_run).run()
    return 0
