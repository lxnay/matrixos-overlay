#!/usr/bin/env python3
"""Clean up old matrixOS kernel ebuilds, keeping the latest N versions.

Uses Portage's version comparison (portage.versions) to rank versions
accurately across sys-kernel/matrixos-{kernel,initramfs,kconfig} and
virtual/dist-kernel, removes obsolete ebuilds, optionally prunes unreferenced
files/ entries, and regenerates each modified package's Manifest once.
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from functools import cmp_to_key
from pathlib import Path
from typing import Iterable, Sequence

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

DEFAULT_KERNEL_PACKAGES: tuple[str, ...] = (
    "sys-kernel/matrixos-kernel",
    "sys-kernel/matrixos-initramfs",
    "sys-kernel/matrixos-kconfig",
    "virtual/dist-kernel",
)
DEFAULT_KEEP = 3

# Match ${FILESDIR}/... or "${FILESDIR}"/... references in ebuilds/skels.
_FILESDIR_REF_RE = re.compile(
    r"""\$\{?FILESDIR\}?["']?/(?P<rest>[^\s"'`;|&()<>]+)"""
)


@dataclass(frozen=True)
class EbuildInfo:
    """Parsed representation of a single ebuild file."""

    pkg: str  # category/pn
    pn: str
    pv: str  # base upstream version (no -rN)
    pr: str  # revision, e.g. "r0", "r1"
    pvr: str  # full version string from filename (e.g. "7.3.10" or "7.0.9-r1")
    path: Path

    @property
    def is_live(self) -> bool:
        return "9999" in self.pv.split(".")


@dataclass
class PackagePlan:
    """Planned cleanup actions for a single package directory."""

    pkg: str
    keep: list[EbuildInfo]
    remove: list[EbuildInfo]
    orphan_files: list[Path]


def vercmp(v1: str, v2: str) -> int:
    """Compare two Portage version strings via portage.versions.vercmp."""
    res = portage_versions.vercmp(v1, v2)
    if res is None:
        raise ValueError(f"Invalid Portage version comparison: {v1!r} vs {v2!r}")
    return int(res)


def sort_versions_desc(versions: Iterable[str]) -> list[str]:
    """Return unique Portage versions sorted newest-first."""
    unique = set(versions)
    return sorted(unique, key=cmp_to_key(vercmp), reverse=True)


def parse_ebuild(repo_root: Path, pkg: str, ebuild_path: Path) -> EbuildInfo | None:
    """Parse an ebuild filename using portage.versions.pkgsplit."""
    if not ebuild_path.name.endswith(".ebuild"):
        return None
    pn = pkg.split("/", 1)[1]
    stem = ebuild_path.name[: -len(".ebuild")]
    if not stem.startswith(f"{pn}-"):
        return None
    split = portage_versions.pkgsplit(stem)
    if split is None:
        return None
    parsed_pn, pv, pr = split
    if parsed_pn != pn:
        return None
    pvr = f"{pv}-{pr}" if pr != "r0" else pv
    return EbuildInfo(
        pkg=pkg,
        pn=pn,
        pv=pv,
        pr=pr,
        pvr=pvr,
        path=ebuild_path,
    )


def discover_ebuilds(repo_root: Path, pkg: str) -> list[EbuildInfo]:
    """Discover all ebuilds in a package directory, sorted newest-first."""
    pkg_dir = repo_root / pkg
    if not pkg_dir.is_dir():
        return []
    items: list[EbuildInfo] = []
    for entry in pkg_dir.iterdir():
        if entry.is_file() and entry.name.endswith(".ebuild"):
            info = parse_ebuild(repo_root, pkg, entry)
            if info is not None:
                items.append(info)
    items.sort(key=cmp_to_key(lambda a, b: vercmp(a.pvr, b.pvr)), reverse=True)
    return items


def _expand_simple_vars(pattern: str, info: EbuildInfo | None) -> str:
    if info is None:
        return pattern
    replacements = {
        "${PN}": info.pn,
        "$PN": info.pn,
        "${PV}": info.pv,
        "$PV": info.pv,
        "${PR}": info.pr,
        "$PR": info.pr,
        "${PVR}": info.pvr,
        "$PVR": info.pvr,
        "${P}": f"{info.pn}-{info.pv}",
        "$P": f"{info.pn}-{info.pv}",
        "${PF}": f"{info.pn}-{info.pvr}",
        "$PF": f"{info.pn}-{info.pvr}",
    }
    out = pattern
    for k, v in replacements.items():
        out = out.replace(k, v)
    return out


def find_orphan_files(
    repo_root: Path,
    pkg: str,
    remaining_ebuilds: Sequence[EbuildInfo],
) -> list[Path]:
    """Find top-level entries in <pkg>/files/ unreferenced by remaining ebuilds or .skel."""
    pkg_dir = repo_root / pkg
    files_dir = pkg_dir / "files"
    if not files_dir.is_dir():
        return []

    sources: list[tuple[Path, EbuildInfo | None]] = [
        (eb.path, eb) for eb in remaining_ebuilds
    ]
    for skel in sorted(pkg_dir.glob("*.skel")):
        sources.append((skel, None))

    referenced_patterns: list[str] = []
    raw_texts: list[str] = []
    for src_path, info in sources:
        try:
            text = src_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        raw_texts.append(text)
        for match in _FILESDIR_REF_RE.finditer(text):
            rest = match.group("rest").rstrip("/")
            top = rest.split("/", 1)[0]
            expanded = _expand_simple_vars(top, info)
            # Replace any remaining unresolved shell vars with wildcard so we stay conservative.
            expanded = re.sub(r"\$\{?[A-Za-z_][A-Za-z0-9_]*\}?", "*", expanded)
            referenced_patterns.append(expanded)

    orphans: list[Path] = []
    for entry in sorted(files_dir.iterdir()):
        name = entry.name
        if any(fnmatch.fnmatch(name, pat) for pat in referenced_patterns):
            continue
        if any(name in txt for txt in raw_texts):
            continue
        orphans.append(entry)
    return orphans


def build_plan_keep_latest(
    repo_root: Path,
    packages: Sequence[str],
    keep: int,
    keep_all_revisions: bool = False,
) -> tuple[list[str], list[PackagePlan]]:
    """Compute cleanup plans keeping the latest `keep` base kernel versions (PV)."""
    if keep < 1:
        raise ValueError("--keep must be at least 1")

    ebuilds_by_pkg: dict[str, list[EbuildInfo]] = {
        pkg: discover_ebuilds(repo_root, pkg) for pkg in packages
    }

    all_non_live_pvs: set[str] = set()
    for items in ebuilds_by_pkg.values():
        for eb in items:
            if not eb.is_live:
                all_non_live_pvs.add(eb.pv)

    ranked_pvs = sort_versions_desc(all_non_live_pvs)
    kept_pvs = ranked_pvs[:keep]
    kept_pv_set = set(kept_pvs)

    plans: list[PackagePlan] = []
    for pkg in packages:
        items = ebuilds_by_pkg[pkg]
        kept: list[EbuildInfo] = []
        removed: list[EbuildInfo] = []

        # Track whether we've already kept the newest revision for a given PV.
        seen_kept_pv: set[str] = set()
        for eb in items:  # already sorted newest PVR first
            if eb.is_live:
                kept.append(eb)
            elif eb.pv in kept_pv_set:
                if keep_all_revisions or eb.pv not in seen_kept_pv:
                    kept.append(eb)
                    seen_kept_pv.add(eb.pv)
                else:
                    removed.append(eb)
            else:
                removed.append(eb)

        orphans = find_orphan_files(repo_root, pkg, kept)
        plans.append(
            PackagePlan(pkg=pkg, keep=kept, remove=removed, orphan_files=orphans)
        )

    return kept_pvs, plans


def build_plan_explicit_versions(
    repo_root: Path,
    packages: Sequence[str],
    target_versions: Sequence[str],
) -> tuple[list[PackagePlan], set[str]]:
    """Compute cleanup plans removing explicitly named versions (exact PVR)."""
    targets = set(target_versions)
    matched: set[str] = set()
    plans: list[PackagePlan] = []
    for pkg in packages:
        items = discover_ebuilds(repo_root, pkg)
        kept: list[EbuildInfo] = []
        removed: list[EbuildInfo] = []
        for eb in items:
            if eb.pvr in targets:
                removed.append(eb)
                matched.add(eb.pvr)
            else:
                kept.append(eb)
        orphans = find_orphan_files(repo_root, pkg, kept)
        plans.append(
            PackagePlan(pkg=pkg, keep=kept, remove=removed, orphan_files=orphans)
        )
    unmatched = targets - matched
    return plans, unmatched


def _is_git_tracked(repo_root: Path, path: Path) -> bool:
    rel = path.relative_to(repo_root)
    proc = subprocess.run(
        ["git", "ls-files", "--error-unmatch", "--", str(rel)],
        cwd=repo_root,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return proc.returncode == 0


def _remove_path(repo_root: Path, path: Path, use_git: bool) -> None:
    rel = path.relative_to(repo_root)
    if use_git and _is_git_tracked(repo_root, path):
        cmd = ["git", "rm", "-q"]
        if path.is_dir():
            cmd.append("-r")
        cmd.extend(["--", str(rel)])
        subprocess.run(cmd, cwd=repo_root, check=True)
    elif path.is_dir():
        shutil.rmtree(path)
    elif path.exists():
        path.unlink()


def execute_plans(
    repo_root: Path,
    plans: Sequence[PackagePlan],
    *,
    dry_run: bool,
    prune_files: bool,
    use_git: bool,
    regen_manifest: bool,
    gentoo_repo: Path | None = None,
) -> int:
    """Execute (or preview) the computed cleanup plans."""
    total_removed = 0
    total_orphans_pruned = 0
    manifest_env: dict[str, str] | None = None

    for plan in plans:
        print(f"==> {plan.pkg}")
        print(
            "  Keep   ({}): {}".format(
                len(plan.keep),
                ", ".join(eb.pvr for eb in plan.keep) if plan.keep else "(none)",
            )
        )
        print(
            "  Remove ({}): {}".format(
                len(plan.remove),
                ", ".join(eb.pvr for eb in plan.remove) if plan.remove else "(none)",
            )
        )
        if plan.orphan_files:
            rel_orphans = [
                str(p.relative_to(repo_root / plan.pkg)) for p in plan.orphan_files
            ]
            action = "Prune " if prune_files else "Orphan"
            print(f"  {action} ({len(rel_orphans)}): {', '.join(rel_orphans)}")

        if not plan.remove and not (prune_files and plan.orphan_files):
            continue

        if plan.remove and not plan.keep:
            sys.stderr.write(
                f"Error: refusing to remove all ebuilds in {plan.pkg}. "
                "At least one ebuild must remain.\n"
            )
            return 1

        if dry_run:
            total_removed += len(plan.remove)
            if prune_files:
                total_orphans_pruned += len(plan.orphan_files)
            continue

        for eb in plan.remove:
            _remove_path(repo_root, eb.path, use_git=use_git)
            total_removed += 1

        if prune_files:
            for orphan in plan.orphan_files:
                _remove_path(repo_root, orphan, use_git=use_git)
                total_orphans_pruned += 1
            files_dir = repo_root / plan.pkg / "files"
            if files_dir.is_dir() and not any(files_dir.iterdir()):
                files_dir.rmdir()

        if regen_manifest and plan.keep:
            if manifest_env is None:
                manifest_env = portage_env.prepare_rootless_env(
                    repo_root, gentoo_repo
                )
            newest_ebuild = plan.keep[0].path
            subprocess.run(
                ["ebuild", str(newest_ebuild), "manifest"],
                cwd=repo_root,
                env=manifest_env,
                check=True,
            )
            manifest_path = repo_root / plan.pkg / "Manifest"
            if use_git and manifest_path.exists():
                subprocess.run(
                    ["git", "add", "--", str(manifest_path.relative_to(repo_root))],
                    cwd=repo_root,
                    check=True,
                )

    prefix = "[DRY-RUN] Would remove" if dry_run else "Removed"
    summary = f"\n{prefix} {total_removed} ebuild(s)"
    if prune_files:
        summary += f" and {total_orphans_pruned} orphan files/ entry(ies)"
    summary += "."
    print(summary)

    any_orphans = any(plan.orphan_files for plan in plans)
    if any_orphans and not prune_files:
        print(
            "Tip: re-run with --prune-files to also remove unreferenced files/ entries."
        )
    return 0


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    default_repo = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description=(
            "Clean up old matrixOS kernel ebuilds using Portage version ranking. "
            "By default, keeps the latest 3 kernel versions across the kernel quartet."
        )
    )
    parser.add_argument(
        "versions",
        nargs="*",
        help=(
            "Optional explicit version(s) (PV or PVR, e.g. 7.0.6 7.0.9-r1) to remove "
            "instead of auto-pruning by --keep."
        ),
    )
    parser.add_argument(
        "-k",
        "--keep",
        type=int,
        default=DEFAULT_KEEP,
        help=f"Number of latest kernel versions (PV) to keep (default: {DEFAULT_KEEP}).",
    )
    parser.add_argument(
        "--keep-all-revisions",
        action="store_true",
        help="Keep all -rN revisions of the kept base versions instead of only the latest revision.",
    )
    parser.add_argument(
        "--prune-files",
        action="store_true",
        help="Also remove entries under files/ that are no longer referenced by any remaining ebuild or .skel.",
    )
    parser.add_argument(
        "-n",
        "--dry-run",
        action="store_true",
        help="Show what would be kept/removed without modifying files or git state.",
    )
    parser.add_argument(
        "--stage",
        action="store_true",
        help="Stage removals and updated Manifests in git (via git rm / git add). By default, only working-tree files are modified.",
    )
    parser.add_argument(
        "--no-git",
        action="store_true",
        help="Do not touch git index (default behavior; kept for compatibility).",
    )
    parser.add_argument(
        "--no-manifest",
        action="store_true",
        help="Skip running 'ebuild <ebuild> manifest' after cleanup.",
    )
    parser.add_argument(
        "--repo",
        type=Path,
        default=default_repo,
        help=f"Path to the matrixos-overlay repository (default: {default_repo}).",
    )
    parser.add_argument(
        "--gentoo-repo",
        type=Path,
        default=None,
        help="Optional path to upstream Gentoo Portage tree (default: .cache/gentoo or /var/db/repos/gentoo).",
    )
    parser.add_argument(
        "--packages",
        nargs="+",
        default=list(DEFAULT_KERNEL_PACKAGES),
        help="Kernel packages to clean (default: matrixos-{kernel,initramfs,kconfig} + virtual/dist-kernel).",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    repo_root = args.repo.resolve()

    if not repo_root.is_dir():
        sys.stderr.write(f"Error: repository directory does not exist: {repo_root}\n")
        return 1

    if args.versions:
        plans, unmatched = build_plan_explicit_versions(
            repo_root, args.packages, args.versions
        )
        if unmatched:
            sys.stderr.write(
                "Error: requested version(s) not found in any kernel package: "
                f"{', '.join(sorted(unmatched))}\n"
            )
            return 1
    else:
        try:
            kept_pvs, plans = build_plan_keep_latest(
                repo_root,
                args.packages,
                keep=args.keep,
                keep_all_revisions=args.keep_all_revisions,
            )
        except ValueError as exc:
            sys.stderr.write(f"Error: {exc}\n")
            return 1
        print(
            f"Keeping latest {args.keep} kernel version(s): "
            f"{', '.join(kept_pvs) if kept_pvs else '(none)'}\n"
        )

    use_git = args.stage and (not args.no_git) and (repo_root / ".git").exists()
    return execute_plans(
        repo_root,
        plans,
        dry_run=args.dry_run,
        prune_files=args.prune_files,
        use_git=use_git,
        regen_manifest=not args.no_manifest,
        gentoo_repo=args.gentoo_repo,
    )


if __name__ == "__main__":
    raise SystemExit(main())
