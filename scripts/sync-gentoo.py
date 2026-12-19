#!/usr/bin/env python3
"""Rootlessly sync an upstream Gentoo Portage snapshot into .cache/gentoo/.

Avoids needing root privileges (`emerge-webrsync` / `emaint sync`) or touching
`/var/db/repos/gentoo`. Supports rsync (official Gentoo rsync mirror), shallow
git (`gentoo-mirror/gentoo`, HTTPS with pre-built md5-cache), and tarball
snapshots (`portage-latest.tar.xz`).
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))
import portage_env  # noqa: E402

DEFAULT_RSYNC_URI = "rsync://rsync.gentoo.org/gentoo-portage/"
DEFAULT_GIT_URI = "https://github.com/gentoo-mirror/gentoo.git"
DEFAULT_TARBALL_URI = "https://distfiles.gentoo.org/snapshots/portage-latest.tar.xz"
SYNC_STAMP_FILE = ".matrixos-last-sync"


def is_fresh(target: Path, max_age_hours: float) -> bool:
    """Return True if target was synced less than `max_age_hours` ago."""
    if max_age_hours <= 0:
        return False
    stamp = target / SYNC_STAMP_FILE
    if not stamp.is_file():
        return False
    age_seconds = time.time() - stamp.stat().st_mtime
    return age_seconds < (max_age_hours * 3600.0)


def _touch_stamp(target: Path) -> None:
    stamp = target / SYNC_STAMP_FILE
    stamp.write_text(f"{int(time.time())}\n", encoding="utf-8")


def choose_method(target: Path, requested: str) -> str:
    """Resolve 'auto' to a concrete sync method based on existing repo and tools."""
    if requested != "auto":
        return requested
    if (target / ".git").exists() and shutil.which("git"):
        return "git"
    if shutil.which("rsync"):
        return "rsync"
    if shutil.which("git"):
        return "git"
    return "tarball"


def sync_via_rsync(
    target: Path,
    uri: str,
    *,
    dry_run: bool = False,
    quiet: bool = False,
) -> None:
    if not shutil.which("rsync"):
        raise RuntimeError("rsync not found in PATH")
    cmd = [
        "rsync",
        "-a",
        "--delete",
        "--no-owner",
        "--no-group",
        "--exclude=/distfiles",
        "--exclude=/packages",
        "--exclude=/local",
        f"--exclude=/{SYNC_STAMP_FILE}",
    ]
    if quiet:
        cmd.append("-q")
    else:
        cmd.append("--info=stats1")
    cmd.extend([uri.rstrip("/") + "/", str(target) + "/"])

    if dry_run:
        print(f"[DRY-RUN] Would run: {' '.join(cmd)}")
        return

    target.mkdir(parents=True, exist_ok=True)
    subprocess.run(cmd, check=True)
    _touch_stamp(target)


def sync_via_git(
    target: Path,
    uri: str,
    *,
    dry_run: bool = False,
    quiet: bool = False,
) -> None:
    if not shutil.which("git"):
        raise RuntimeError("git not found in PATH")

    if (target / ".git").exists():
        cmds = [
            ["git", "-C", str(target), "fetch", "--depth=1", "origin"]
            + (["--quiet"] if quiet else []),
            ["git", "-C", str(target), "reset", "--hard", "FETCH_HEAD"]
            + (["--quiet"] if quiet else []),
            ["git", "-C", str(target), "clean", "-fdx", "-e", SYNC_STAMP_FILE],
        ]
    else:
        if target.exists() and any(target.iterdir()):
            raise RuntimeError(
                f"Target directory {target} exists and is not a git repo. "
                "Remove it or use --method rsync/tarball."
            )
        cmds = [
            ["git", "clone", "--depth=1", "--single-branch"]
            + (["--quiet"] if quiet else [])
            + [uri, str(target)]
        ]

    if dry_run:
        for cmd in cmds:
            print(f"[DRY-RUN] Would run: {' '.join(cmd)}")
        return

    target.parent.mkdir(parents=True, exist_ok=True)
    for cmd in cmds:
        subprocess.run(cmd, check=True)
    _touch_stamp(target)


def sync_via_tarball(
    target: Path,
    uri: str,
    *,
    dry_run: bool = False,
    quiet: bool = False,
) -> None:
    downloader = shutil.which("curl") or shutil.which("wget")
    if not downloader:
        raise RuntimeError("Neither curl nor wget found in PATH")
    if not shutil.which("tar"):
        raise RuntimeError("tar not found in PATH")

    if dry_run:
        print(
            f"[DRY-RUN] Would download {uri} with {Path(downloader).name} "
            f"and extract into {target}"
        )
        return

    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".sync-tarball-") as tmp:
        tmp_path = Path(tmp)
        archive = tmp_path / "portage-latest.tar.xz"
        extract_dir = tmp_path / "extract"
        extract_dir.mkdir()

        if Path(downloader).name == "curl":
            dl_cmd = ["curl", "-fsSL", "-o", str(archive), uri]
        else:
            dl_cmd = ["wget", "-q" if quiet else "-nv", "-O", str(archive), uri]
        subprocess.run(dl_cmd, check=True)

        subprocess.run(
            ["tar", "-xJf", str(archive), "-C", str(extract_dir)],
            check=True,
        )

        # Official Gentoo snapshot extracts a top-level 'portage/' directory.
        extracted_root = extract_dir / "portage"
        if not extracted_root.is_dir():
            subdirs = [p for p in extract_dir.iterdir() if p.is_dir()]
            extracted_root = subdirs[0] if len(subdirs) == 1 else extract_dir

        backup = target.parent / f".{target.name}.old"
        if backup.exists():
            shutil.rmtree(backup)
        if target.exists():
            target.rename(backup)
        try:
            extracted_root.rename(target)
        except Exception:
            if backup.exists() and not target.exists():
                backup.rename(target)
            raise
        finally:
            if backup.exists():
                shutil.rmtree(backup, ignore_errors=True)

    _touch_stamp(target)


def sync_gentoo_tree(
    target: Path,
    *,
    method: str = "auto",
    rsync_uri: str = DEFAULT_RSYNC_URI,
    git_uri: str = DEFAULT_GIT_URI,
    tarball_uri: str = DEFAULT_TARBALL_URI,
    max_age_hours: float = 0.0,
    dry_run: bool = False,
    quiet: bool = False,
) -> str:
    """Sync Gentoo Portage into `target` rootlessly. Returns the method used or 'cached'."""
    target = target.resolve()
    if is_fresh(target, max_age_hours):
        if not quiet:
            print(
                f"Local Gentoo snapshot at {target} is fresh "
                f"(< {max_age_hours:g}h old); skipping sync.",
                file=sys.stderr,
            )
        return "cached"

    chosen = choose_method(target, method)
    if chosen == "rsync":
        try:
            sync_via_rsync(target, rsync_uri, dry_run=dry_run, quiet=quiet)
            return "rsync"
        except subprocess.CalledProcessError:
            # If auto mode failed on a fresh target (e.g. port 873 blocked), fall back to HTTPS git.
            if (
                method == "auto"
                and shutil.which("git")
                and (not target.exists() or not any(target.iterdir()))
            ):
                if not quiet:
                    print(
                        "rsync failed; falling back to shallow git clone over HTTPS...",
                        file=sys.stderr,
                    )
                sync_via_git(target, git_uri, dry_run=dry_run, quiet=quiet)
                return "git"
            raise
    if chosen == "git":
        sync_via_git(target, git_uri, dry_run=dry_run, quiet=quiet)
        return "git"
    if chosen == "tarball":
        sync_via_tarball(target, tarball_uri, dry_run=dry_run, quiet=quiet)
        return "tarball"
    raise ValueError(f"Unsupported sync method: {chosen!r}")


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    default_repo = Path(__file__).resolve().parent.parent
    default_target = portage_env.default_local_gentoo_repo(default_repo)

    parser = argparse.ArgumentParser(
        description=(
            "Sync a local rootless Gentoo Portage snapshot into .cache/gentoo/ "
            "without requiring root or emerge-webrsync."
        )
    )
    parser.add_argument(
        "--target",
        type=Path,
        default=default_target,
        help=f"Destination directory for Gentoo Portage tree (default: {default_target}).",
    )
    parser.add_argument(
        "--method",
        choices=("auto", "rsync", "git", "tarball"),
        default="auto",
        help="Sync transport (default: auto — prefers rsync, falls back to HTTPS git).",
    )
    parser.add_argument(
        "--max-age",
        type=float,
        default=0.0,
        help="Skip sync if local snapshot was synced within this many hours (default: 0, always sync).",
    )
    parser.add_argument(
        "--rsync-uri",
        default=DEFAULT_RSYNC_URI,
        help=f"Gentoo rsync URI (default: {DEFAULT_RSYNC_URI}).",
    )
    parser.add_argument(
        "--git-uri",
        default=DEFAULT_GIT_URI,
        help=f"Gentoo git mirror URI (default: {DEFAULT_GIT_URI}).",
    )
    parser.add_argument(
        "--tarball-uri",
        default=DEFAULT_TARBALL_URI,
        help=f"Gentoo tarball snapshot URI (default: {DEFAULT_TARBALL_URI}).",
    )
    parser.add_argument(
        "-n",
        "--dry-run",
        action="store_true",
        help="Print what sync command would run without modifying disk state.",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Suppress informational sync output.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        used = sync_gentoo_tree(
            args.target,
            method=args.method,
            rsync_uri=args.rsync_uri,
            git_uri=args.git_uri,
            tarball_uri=args.tarball_uri,
            max_age_hours=args.max_age,
            dry_run=args.dry_run,
            quiet=args.quiet,
        )
    except (RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        sys.stderr.write(f"Error syncing Gentoo Portage tree: {exc}\n")
        return 1

    if not args.quiet and not args.dry_run and used != "cached":
        print(f"Synced Gentoo Portage tree to {args.target.resolve()} via {used}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
