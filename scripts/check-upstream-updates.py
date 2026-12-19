#!/usr/bin/env python3
"""Check matrixos-overlay packages for newer versions in official Gentoo Portage.

Compares each package in this overlay against the local Gentoo Portage tree
(default: /var/db/repos/gentoo) using Portage's version comparison rules
(portage.versions.vercmp) and flags packages with upstream updates to stdout.

Designed for both human operators (concise table output) and LLM skills
(--json output with exact Gentoo base/target ebuild paths and files/ deltas).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from functools import cmp_to_key
from pathlib import Path
from typing import Sequence

try:
    import portage.versions as portage_versions
except ImportError as exc:
    sys.stderr.write(
        f"Error: failed to import 'portage.versions' ({exc}). "
        "Run this script with a Python interpreter that has Portage installed.\n"
    )
    sys.exit(1)

sys.path.insert(0, str(Path(__file__).resolve().parent))
import portage_env  # noqa: E402


def _load_sync_gentoo():
    script_path = Path(__file__).resolve().parent / "sync-gentoo.py"
    spec = importlib.util.spec_from_file_location("sync_gentoo", script_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load {script_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

# Non-package top-level directories in a Gentoo overlay.
SKIP_TOP_DIRS: frozenset[str] = frozenset(
    {
        "eclass",
        "licenses",
        "metadata",
        "profiles",
        "scripts",
    }
)

# Packages intentionally managed outside upstream Gentoo bumps.
DEFAULT_EXCLUDED_PACKAGES: frozenset[str] = frozenset(
    {
        # Versioned in lockstep with sys-kernel/matrixos-{kernel,initramfs,kconfig}.
        "virtual/dist-kernel",
    }
)

_KEYWORDS_RE = re.compile(
    r"""^\s*KEYWORDS\+?\s*=\s*(?P<q>["'])(?P<val>[^"']*)(?P=q)""",
    re.MULTILINE,
)


@dataclass(frozen=True)
class EbuildCandidate:
    pn: str
    pv: str
    pr: str
    pvr: str
    path: Path
    keywords: tuple[str, ...]

    @property
    def is_live(self) -> bool:
        return "9999" in self.pv.split(".")

    def arch_status(self, arch: str) -> str:
        """Return 'stable', 'testing', 'masked', or 'unkeyworded' for arch."""
        if arch in self.keywords:
            return "stable"
        if f"~{arch}" in self.keywords:
            return "testing"
        if f"-{arch}" in self.keywords or "-*" in self.keywords:
            return "masked"
        return "unkeyworded"

    def arch_keyword_label(self, arch: str) -> str:
        status = self.arch_status(arch)
        if status == "stable":
            return arch
        if status == "testing":
            return f"~{arch}"
        if status == "masked":
            return f"-{arch}"
        return "unkeyworded"


@dataclass(frozen=True)
class PackageCheckResult:
    package: str
    status: str  # outdated, up_to_date, ahead, overlay_only, excluded, no_eligible_upstream
    overlay_version: str | None
    gentoo_version: str | None
    gentoo_keyword: str | None
    gentoo_stable_version: str | None
    overlay_ebuild: str | None
    gentoo_ebuild: str | None
    gentoo_base_ebuild: str | None
    overlay_only_files: list[str]
    gentoo_only_files: list[str]
    shared_files: list[str]


def vercmp(v1: str, v2: str) -> int:
    res = portage_versions.vercmp(v1, v2)
    if res is None:
        raise ValueError(f"Invalid Portage version comparison: {v1!r} vs {v2!r}")
    return int(res)


def extract_keywords(ebuild_path: Path) -> tuple[str, ...]:
    """Extract KEYWORDS tokens from an ebuild file (preferring non-empty assignments)."""
    try:
        text = ebuild_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ()

    found_non_empty: list[str] = []
    for match in _KEYWORDS_RE.finditer(text):
        tokens = match.group("val").split()
        if tokens:
            found_non_empty.extend(tokens)
    return tuple(found_non_empty)


def list_package_ebuilds(repo_root: Path, pkg: str) -> list[EbuildCandidate]:
    """List parsed ebuilds in <repo_root>/<pkg>, sorted newest-first by Portage PVR."""
    pkg_dir = repo_root / pkg
    if not pkg_dir.is_dir():
        return []
    pn = pkg.split("/", 1)[1]
    candidates: list[EbuildCandidate] = []
    for entry in pkg_dir.iterdir():
        if not entry.is_file() or not entry.name.endswith(".ebuild"):
            continue
        stem = entry.name[: -len(".ebuild")]
        if not stem.startswith(f"{pn}-"):
            continue
        split = portage_versions.pkgsplit(stem)
        if split is None:
            continue
        parsed_pn, pv, pr = split
        if parsed_pn != pn:
            continue
        pvr = f"{pv}-{pr}" if pr != "r0" else pv
        candidates.append(
            EbuildCandidate(
                pn=pn,
                pv=pv,
                pr=pr,
                pvr=pvr,
                path=entry,
                keywords=extract_keywords(entry),
            )
        )
    candidates.sort(
        key=cmp_to_key(lambda a, b: vercmp(a.pvr, b.pvr)),
        reverse=True,
    )
    return candidates


def list_files_dir(repo_root: Path, pkg: str) -> set[str]:
    """Return relative file paths under <repo_root>/<pkg>/files/."""
    files_dir = repo_root / pkg / "files"
    if not files_dir.is_dir():
        return set()
    entries: set[str] = set()
    for p in files_dir.rglob("*"):
        if p.is_file():
            entries.add(str(p.relative_to(files_dir)))
    return entries


def discover_overlay_packages(overlay_root: Path) -> list[str]:
    """Discover all <category>/<pkg> directories in the overlay."""
    packages: list[str] = []
    for cat_dir in sorted(overlay_root.iterdir()):
        if not cat_dir.is_dir():
            continue
        cat_name = cat_dir.name
        if cat_name.startswith(".") or cat_name in SKIP_TOP_DIRS:
            continue
        for pkg_dir in sorted(cat_dir.iterdir()):
            if not pkg_dir.is_dir() or pkg_dir.name.startswith("."):
                continue
            if any(p.suffix == ".ebuild" for p in pkg_dir.iterdir() if p.is_file()):
                packages.append(f"{cat_name}/{pkg_dir.name}")
    return packages


def _find_gentoo_base_ebuild(
    overlay_latest: EbuildCandidate,
    gentoo_candidates: Sequence[EbuildCandidate],
) -> EbuildCandidate | None:
    """Find the closest upstream Gentoo ebuild matching the overlay's current version.

    Prefers an exact PVR match; otherwise falls back to the newest Gentoo ebuild
    with the same base PV (useful when the overlay added a local -rN revbump).
    """
    for cand in gentoo_candidates:
        if cand.pvr == overlay_latest.pvr:
            return cand
    for cand in gentoo_candidates:
        if cand.pv == overlay_latest.pv:
            return cand
    return None


def check_package(
    overlay_root: Path,
    gentoo_root: Path,
    pkg: str,
    *,
    arch: str = "amd64",
    stable_only: bool = False,
    include_live: bool = False,
    ignore_keywords: bool = False,
    excluded_packages: frozenset[str] = DEFAULT_EXCLUDED_PACKAGES,
) -> PackageCheckResult:
    """Compare a single overlay package against upstream Gentoo Portage."""
    overlay_all = list_package_ebuilds(overlay_root, pkg)
    overlay_eligible = (
        overlay_all if include_live else [c for c in overlay_all if not c.is_live]
    )
    overlay_latest = overlay_eligible[0] if overlay_eligible else (
        overlay_all[0] if overlay_all else None
    )

    if not overlay_all and pkg not in excluded_packages:
        return PackageCheckResult(
            package=pkg,
            status="not_in_overlay",
            overlay_version=None,
            gentoo_version=None,
            gentoo_keyword=None,
            gentoo_stable_version=None,
            overlay_ebuild=None,
            gentoo_ebuild=None,
            gentoo_base_ebuild=None,
            overlay_only_files=[],
            gentoo_only_files=[],
            shared_files=[],
        )

    if pkg in excluded_packages:
        return PackageCheckResult(
            package=pkg,
            status="excluded",
            overlay_version=overlay_latest.pvr if overlay_latest else None,
            gentoo_version=None,
            gentoo_keyword=None,
            gentoo_stable_version=None,
            overlay_ebuild=str(overlay_latest.path) if overlay_latest else None,
            gentoo_ebuild=None,
            gentoo_base_ebuild=None,
            overlay_only_files=[],
            gentoo_only_files=[],
            shared_files=[],
        )

    gentoo_all = list_package_ebuilds(gentoo_root, pkg)
    if not gentoo_all:
        return PackageCheckResult(
            package=pkg,
            status="overlay_only",
            overlay_version=overlay_latest.pvr if overlay_latest else None,
            gentoo_version=None,
            gentoo_keyword=None,
            gentoo_stable_version=None,
            overlay_ebuild=str(overlay_latest.path) if overlay_latest else None,
            gentoo_ebuild=None,
            gentoo_base_ebuild=None,
            overlay_only_files=[],
            gentoo_only_files=[],
            shared_files=[],
        )

    gentoo_non_live = (
        gentoo_all if include_live else [c for c in gentoo_all if not c.is_live]
    )

    def _keyword_ok(cand: EbuildCandidate) -> bool:
        if ignore_keywords:
            return True
        st = cand.arch_status(arch)
        if stable_only:
            return st == "stable"
        return st in ("stable", "testing")

    gentoo_eligible = [c for c in gentoo_non_live if _keyword_ok(c)]
    gentoo_stable = [c for c in gentoo_non_live if c.arch_status(arch) == "stable"]
    gentoo_stable_ver = gentoo_stable[0].pvr if gentoo_stable else None

    overlay_files = list_files_dir(overlay_root, pkg)
    gentoo_files = list_files_dir(gentoo_root, pkg)
    overlay_only_files = sorted(overlay_files - gentoo_files)
    gentoo_only_files = sorted(gentoo_files - overlay_files)
    shared_files = sorted(overlay_files & gentoo_files)

    if not gentoo_eligible or overlay_latest is None:
        return PackageCheckResult(
            package=pkg,
            status="no_eligible_upstream",
            overlay_version=overlay_latest.pvr if overlay_latest else None,
            gentoo_version=None,
            gentoo_keyword=None,
            gentoo_stable_version=gentoo_stable_ver,
            overlay_ebuild=str(overlay_latest.path) if overlay_latest else None,
            gentoo_ebuild=None,
            gentoo_base_ebuild=None,
            overlay_only_files=overlay_only_files,
            gentoo_only_files=gentoo_only_files,
            shared_files=shared_files,
        )

    gentoo_latest = gentoo_eligible[0]
    gentoo_base = _find_gentoo_base_ebuild(overlay_latest, gentoo_non_live)
    cmp_val = vercmp(gentoo_latest.pvr, overlay_latest.pvr)
    if cmp_val > 0:
        status = "outdated"
    elif cmp_val == 0:
        status = "up_to_date"
    else:
        status = "ahead"

    return PackageCheckResult(
        package=pkg,
        status=status,
        overlay_version=overlay_latest.pvr,
        gentoo_version=gentoo_latest.pvr,
        gentoo_keyword=gentoo_latest.arch_keyword_label(arch),
        gentoo_stable_version=gentoo_stable_ver,
        overlay_ebuild=str(overlay_latest.path),
        gentoo_ebuild=str(gentoo_latest.path),
        gentoo_base_ebuild=str(gentoo_base.path) if gentoo_base else None,
        overlay_only_files=overlay_only_files,
        gentoo_only_files=gentoo_only_files,
        shared_files=shared_files,
    )


def format_table(results: Sequence[PackageCheckResult], show_all: bool) -> str:
    rows = (
        list(results)
        if show_all
        else [r for r in results if r.status == "outdated"]
    )
    if not rows:
        return "All checked overlay packages are up to date with upstream Gentoo Portage."

    headers = ("PACKAGE", "STATUS", "OVERLAY", "GENTOO", "KEYWORD", "NOTES")
    formatted_rows: list[tuple[str, ...]] = []
    for r in rows:
        notes: list[str] = []
        if r.overlay_only_files:
            notes.append(f"+{len(r.overlay_only_files)} local file(s)")
        if (
            r.status == "outdated"
            and r.gentoo_keyword
            and r.gentoo_keyword.startswith("~")
            and r.gentoo_stable_version
            and r.overlay_version
            and vercmp(r.gentoo_stable_version, r.overlay_version) > 0
        ):
            notes.append(f"stable: {r.gentoo_stable_version}")
        if r.status == "outdated" and r.gentoo_base_ebuild is None:
            notes.append("no matching gentoo base")
        formatted_rows.append(
            (
                r.package,
                r.status,
                r.overlay_version or "-",
                r.gentoo_version or "-",
                r.gentoo_keyword or "-",
                "; ".join(notes),
            )
        )

    widths = [
        max(len(headers[i]), *(len(row[i]) for row in formatted_rows))
        for i in range(len(headers))
    ]

    def _fmt(cols: tuple[str, ...]) -> str:
        return "  ".join(col.ljust(widths[i]) for i, col in enumerate(cols)).rstrip()

    lines = [_fmt(headers), _fmt(tuple("-" * w for w in widths))]
    lines.extend(_fmt(row) for row in formatted_rows)
    return "\n".join(lines)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    default_overlay = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description=(
            "Check overlay packages against upstream Gentoo Portage and flag "
            "packages that have newer versions available."
        )
    )
    parser.add_argument(
        "packages",
        nargs="*",
        help="Optional specific <category>/<pkg> atom(s) to check (default: all overlay packages).",
    )
    parser.add_argument(
        "--overlay-repo",
        type=Path,
        default=default_overlay,
        help=f"Path to matrixos-overlay (default: {default_overlay}).",
    )
    parser.add_argument(
        "--gentoo-repo",
        type=Path,
        default=None,
        help=(
            "Path to upstream Gentoo Portage tree "
            "(default: <overlay>/.cache/gentoo if present or with --sync, "
            "falling back to /var/db/repos/gentoo)."
        ),
    )
    parser.add_argument(
        "--sync",
        action="store_true",
        help=(
            "Force-refresh the local Gentoo Portage snapshot in "
            "<overlay>/.cache/gentoo (or --gentoo-repo) before checking."
        ),
    )
    parser.add_argument(
        "--no-sync",
        action="store_true",
        help="Disable automatic rootless sync into .cache/gentoo when existing trees are > --max-age old.",
    )
    parser.add_argument(
        "--sync-method",
        choices=("auto", "rsync", "git", "tarball"),
        default="auto",
        help="Sync transport used when syncing .cache/gentoo (default: auto).",
    )
    parser.add_argument(
        "--max-age",
        type=float,
        default=None,
        help=(
            f"Max snapshot age in hours before auto-syncing .cache/gentoo "
            f"(default: {portage_env.DEFAULT_GENTOO_MAX_AGE_HOURS:g}h; with --sync defaults to 0)."
        ),
    )
    parser.add_argument(
        "--arch",
        default="amd64",
        help="Target Portage arch for keyword filtering (default: amd64).",
    )
    parser.add_argument(
        "--stable-only",
        action="store_true",
        help="Only consider stable upstream Gentoo versions (e.g. 'amd64', excluding '~amd64').",
    )
    parser.add_argument(
        "--include-live",
        action="store_true",
        help="Include live 9999 ebuilds when ranking versions.",
    )
    parser.add_argument(
        "--ignore-keywords",
        action="store_true",
        help="Ignore KEYWORDS filtering when selecting the newest Gentoo ebuild.",
    )
    parser.add_argument(
        "--include-excluded",
        action="store_true",
        help="Also check normally excluded packages such as virtual/dist-kernel.",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        dest="show_all",
        help="Show all packages (including up_to_date, ahead, overlay_only, excluded), not just outdated ones.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON to stdout (for LLM/skill automation).",
    )
    parser.add_argument(
        "--fail-on-updates",
        action="store_true",
        help="Exit with code 2 if one or more outdated packages are found (useful for CI/cron).",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    overlay_root = args.overlay_repo.resolve()

    if not overlay_root.is_dir():
        sys.stderr.write(f"Error: overlay directory not found: {overlay_root}\n")
        return 1

    effective_max_age = (
        args.max_age
        if args.max_age is not None
        else (0.0 if args.sync else portage_env.DEFAULT_GENTOO_MAX_AGE_HOURS)
    )

    def _do_sync(target: Path) -> None:
        sync_mod = _load_sync_gentoo()
        sync_mod.sync_gentoo_tree(
            target,
            method=args.sync_method,
            max_age_hours=effective_max_age if args.sync else 0.0,
            quiet=args.as_json,
        )

    try:
        gentoo_root = portage_env.ensure_fresh_gentoo_repo(
            overlay_root,
            args.gentoo_repo,
            force_sync=args.sync,
            no_sync=args.no_sync,
            max_age_hours=effective_max_age,
            sync_fn=_do_sync,
            quiet=args.as_json,
        )
    except (RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        sys.stderr.write(f"Error syncing Gentoo Portage snapshot: {exc}\n")
        return 1

    if not gentoo_root.is_dir():
        sys.stderr.write(
            f"Error: Gentoo Portage directory not found: {gentoo_root}\n"
            "Pass --sync to pull a local rootless snapshot, or --gentoo-repo <path>.\n"
        )
        return 1

    packages = (
        list(args.packages)
        if args.packages
        else discover_overlay_packages(overlay_root)
    )
    excluded = frozenset() if args.include_excluded else DEFAULT_EXCLUDED_PACKAGES

    results = [
        check_package(
            overlay_root,
            gentoo_root,
            pkg,
            arch=args.arch,
            stable_only=args.stable_only,
            include_live=args.include_live,
            ignore_keywords=args.ignore_keywords,
            excluded_packages=excluded,
        )
        for pkg in packages
    ]

    outdated = [r for r in results if r.status == "outdated"]

    if args.as_json:
        payload = {
            "overlay_repo": str(overlay_root),
            "gentoo_repo": str(gentoo_root),
            "arch": args.arch,
            "stable_only": args.stable_only,
            "outdated_count": len(outdated),
            "packages": [
                asdict(r)
                for r in (results if args.show_all else outdated)
            ],
        }
        print(json.dumps(payload, indent=2))
    else:
        print(format_table(results, show_all=args.show_all))
        if not args.show_all and outdated:
            print(f"\nFound {len(outdated)} package(s) with upstream Gentoo updates.")

    if args.fail_on_updates and outdated:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
