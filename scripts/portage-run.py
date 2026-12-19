#!/usr/bin/env python3
"""Run Portage/pkgcheck commands rootlessly against the local overlay cache.

Examples:
    ./scripts/portage-run.py ebuild media-video/pipewire/pipewire-1.6.11.ebuild manifest
    ./scripts/portage-run.py ebuild media-video/pipewire/pipewire-1.6.11.ebuild prepare
    ./scripts/portage-run.py pkgcheck scan --repo matrixos media-video/pipewire
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))
import portage_env  # noqa: E402


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    default_repo = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description=(
            "Execute a Portage/pkgcheck command (e.g. ebuild, pkgcheck) with a "
            "rootless environment backed by <repo>/.cache/."
        )
    )
    parser.add_argument(
        "--repo",
        type=Path,
        default=default_repo,
        help=f"Path to matrixos-overlay (default: {default_repo}).",
    )
    parser.add_argument(
        "--gentoo-repo",
        type=Path,
        default=None,
        help="Optional override path for the Gentoo Portage tree.",
    )
    parser.add_argument(
        "command",
        nargs=argparse.REMAINDER,
        help="Command and arguments to execute (prefix with '--' if options collide).",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    cmd = list(args.command)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        sys.stderr.write(
            "Error: no command specified. Example:\n"
            "  ./scripts/portage-run.py ebuild <cat>/<pkg>/<ebuild> manifest\n"
            "  ./scripts/portage-run.py pkgcheck scan --repo matrixos <cat>/<pkg>\n"
        )
        return 1

    env = portage_env.prepare_rootless_env(args.repo, args.gentoo_repo)
    try:
        os.execvpe(cmd[0], cmd, env)
    except FileNotFoundError:
        sys.stderr.write(f"Error: command not found in PATH: {cmd[0]}\n")
        return 127


if __name__ == "__main__":
    raise SystemExit(main())
