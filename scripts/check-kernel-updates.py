#!/usr/bin/env python3
"""Check for newer upstream matrixos-kernel tags and linux-firmware updates.

Queries upstream git tags (`refs/tags/matrixos-*`) on
https://github.com/lxnay/matrixos-kernel.git via `git ls-remote` (rootless,
no auth or GitHub API token required), ranks versions using Portage's
versioning rules (`portage.versions`), compares against the local kernel
quartet in matrixos-overlay, and checks whether the `>=sys-kernel/linux-firmware`
floor in `sys-kernel/matrixos-initramfs/matrixos-initramfs.skel` is behind
upstream Gentoo Portage (`.cache/gentoo` or `/var/db/repos/gentoo`).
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

DEFAULT_KERNEL_REPO_URL = "https://github.com/lxnay/matrixos-kernel.git"
DEFAULT_TAG_PREFIX = "matrixos-"
KERNEL_QUARTET: tuple[str, ...] = (
    "sys-kernel/matrixos-kernel",
    "sys-kernel/matrixos-initramfs",
    "sys-kernel/matrixos-kconfig",
    "virtual/dist-kernel",
)
INITRAMFS_SKEL_REL = Path("sys-kernel/matrixos-initramfs/matrixos-initramfs.skel")
_PRERELEASE_RE = re.compile(r"_(alpha|beta|pre|rc)\d*")
_LINUX_FW_DEP_RE = re.compile(
    r""">=\s*sys-kernel/linux-firmware-([0-9][0-9A-Za-z._-]*)"""
)
_KEYWORDS_RE = re.compile(
    r"""^\s*KEYWORDS\+?\s*=\s*(?P<q>["'])(?P<val>[^"']*)(?P=q)""",
    re.MULTILINE,
)


def _load_sync_gentoo():
    script_path = Path(__file__).resolve().parent / "sync-gentoo.py"
    spec = importlib.util.spec_from_file_location("sync_gentoo", script_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load {script_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@dataclass(frozen=True)
class LinuxFirmwareReport:
    gentoo_repo: str | None
    pinned_version: str | None
    gentoo_stable: str | None
    gentoo_latest: str | None
    gentoo_latest_keyword: str | None
    stable_update_available: bool
    testing_update_available: bool


@dataclass(frozen=True)
class KernelUpdateReport:
    status: str  # update_available, up_to_date, ahead, no_upstream_tags
    repo_url: str
    tag_prefix: str
    local_latest: str | None
    local_versions: list[str]
    quartet_aligned: bool
    quartet_latest: dict[str, str | None]
    upstream_latest: str | None
    upstream_latest_tag: str | None
    available_updates: list[str]
    ignored_tags: list[str]
    linux_firmware: LinuxFirmwareReport


def vercmp(v1: str, v2: str) -> int:
    res = portage_versions.vercmp(v1, v2)
    if res is None:
        raise ValueError(f"Invalid Portage version comparison: {v1!r} vs {v2!r}")
    return int(res)


def sort_versions_desc(versions: Iterable[str]) -> list[str]:
    return sorted(set(versions), key=cmp_to_key(vercmp), reverse=True)


def is_prerelease(ver: str) -> bool:
    return bool(_PRERELEASE_RE.search(ver))


def is_live_version(pv: str) -> bool:
    """Return True for Gentoo live versions such as 9999 or 99999999."""
    return any(
        len(part) >= 4 and set(part) == {"9"}
        for part in pv.split(".")
    )


def discover_local_pvs(repo_root: Path, pkg: str) -> list[str]:
    """Return unique non-live base versions (PV) in `<repo_root>/<pkg>`, newest-first."""
    pkg_dir = repo_root / pkg
    if not pkg_dir.is_dir():
        return []
    pn = pkg.split("/", 1)[1]
    pvs: set[str] = set()
    for entry in pkg_dir.iterdir():
        if not entry.is_file() or not entry.name.endswith(".ebuild"):
            continue
        stem = entry.name[: -len(".ebuild")]
        if not stem.startswith(f"{pn}-"):
            continue
        split = portage_versions.pkgsplit(stem)
        if split is None:
            continue
        parsed_pn, pv, _pr = split
        if parsed_pn != pn or is_live_version(pv):
            continue
        pvs.add(pv)
    return sort_versions_desc(pvs)


def parse_pinned_linux_firmware(repo_root: Path) -> str | None:
    """Extract the `>=sys-kernel/linux-firmware-<ver>` floor from matrixos-initramfs.skel."""
    skel = repo_root / INITRAMFS_SKEL_REL
    if not skel.is_file():
        return None
    text = skel.read_text(encoding="utf-8", errors="replace")
    match = _LINUX_FW_DEP_RE.search(text)
    if not match:
        return None
    ver = match.group(1)
    return ver if portage_versions.ververify(ver) else None


def _extract_keywords(ebuild_path: Path) -> tuple[str, ...]:
    try:
        text = ebuild_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ()
    tokens: list[str] = []
    for match in _KEYWORDS_RE.finditer(text):
        vals = match.group("val").split()
        if vals:
            tokens.extend(vals)
    return tuple(tokens)


def check_linux_firmware(
    repo_root: Path,
    gentoo_repo: Path | None,
    *,
    arch: str = "amd64",
) -> LinuxFirmwareReport:
    """Compare matrixos-initramfs.skel's linux-firmware pin against Gentoo Portage."""
    pinned = parse_pinned_linux_firmware(repo_root)
    if gentoo_repo is None or not (gentoo_repo / "sys-kernel" / "linux-firmware").is_dir():
        return LinuxFirmwareReport(
            gentoo_repo=str(gentoo_repo) if gentoo_repo and gentoo_repo.is_dir() else None,
            pinned_version=pinned,
            gentoo_stable=None,
            gentoo_latest=None,
            gentoo_latest_keyword=None,
            stable_update_available=False,
            testing_update_available=False,
        )

    fw_dir = gentoo_repo / "sys-kernel" / "linux-firmware"
    stable_vers: list[str] = []
    eligible: list[tuple[str, str]] = []  # (pvr, keyword_label)

    for entry in fw_dir.iterdir():
        if not entry.is_file() or not entry.name.endswith(".ebuild"):
            continue
        stem = entry.name[: -len(".ebuild")]
        if not stem.startswith("linux-firmware-"):
            continue
        split = portage_versions.pkgsplit(stem)
        if split is None:
            continue
        parsed_pn, pv, pr = split
        if parsed_pn != "linux-firmware" or is_live_version(pv):
            continue
        pvr = f"{pv}-{pr}" if pr != "r0" else pv
        kws = _extract_keywords(entry)
        if arch in kws:
            stable_vers.append(pvr)
            eligible.append((pvr, arch))
        elif f"~{arch}" in kws:
            eligible.append((pvr, f"~{arch}"))

    stable_sorted = sort_versions_desc(stable_vers)
    gentoo_stable = stable_sorted[0] if stable_sorted else None

    eligible.sort(key=cmp_to_key(lambda a, b: vercmp(a[0], b[0])), reverse=True)
    gentoo_latest, latest_kw = eligible[0] if eligible else (None, None)

    stable_update = (
        pinned is not None
        and gentoo_stable is not None
        and vercmp(gentoo_stable, pinned) > 0
    )
    testing_update = (
        pinned is not None
        and gentoo_latest is not None
        and vercmp(gentoo_latest, pinned) > 0
        and gentoo_latest != gentoo_stable
    )

    return LinuxFirmwareReport(
        gentoo_repo=str(gentoo_repo),
        pinned_version=pinned,
        gentoo_stable=gentoo_stable,
        gentoo_latest=gentoo_latest,
        gentoo_latest_keyword=latest_kw,
        stable_update_available=stable_update,
        testing_update_available=testing_update,
    )


def parse_ls_remote_tags(
    output: str,
    *,
    tag_prefix: str = DEFAULT_TAG_PREFIX,
    exclude_prerelease: bool = False,
) -> tuple[list[str], list[str]]:
    """Parse `git ls-remote --tags --refs` output into (valid_versions, ignored_tags).

    Returned `valid_versions` are unique Portage-valid versions sorted newest-first.
    """
    valid: set[str] = set()
    ignored: list[str] = []

    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split()
        ref = parts[-1]
        if ref.endswith("^{}"):
            continue
        if ref.startswith("refs/tags/"):
            tag = ref[len("refs/tags/") :]
        else:
            tag = ref
        if not tag.startswith(tag_prefix):
            continue
        candidate = tag[len(tag_prefix) :]
        if not candidate or not portage_versions.ververify(candidate):
            ignored.append(tag)
            continue
        if exclude_prerelease and is_prerelease(candidate):
            ignored.append(tag)
            continue
        valid.add(candidate)

    return sort_versions_desc(valid), sorted(set(ignored))


def fetch_upstream_tags_output(
    repo_url: str,
    *,
    tag_prefix: str = DEFAULT_TAG_PREFIX,
    timeout: int = 30,
) -> str:
    """Query upstream tags via `git ls-remote --tags --refs` without auth or clone."""
    cmd = [
        "git",
        "ls-remote",
        "--tags",
        "--refs",
        repo_url,
        f"refs/tags/{tag_prefix}*",
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=True,
    )
    return proc.stdout


def check_kernel_updates(
    repo_root: Path,
    *,
    repo_url: str = DEFAULT_KERNEL_REPO_URL,
    tag_prefix: str = DEFAULT_TAG_PREFIX,
    exclude_prerelease: bool = False,
    ls_remote_output: str | None = None,
    gentoo_repo: Path | None = None,
    arch: str = "amd64",
    timeout: int = 30,
) -> KernelUpdateReport:
    """Compare local kernel quartet versions against upstream matrixos-kernel tags."""
    quartet_pvs = {pkg: discover_local_pvs(repo_root, pkg) for pkg in KERNEL_QUARTET}
    quartet_latest = {
        pkg: (pvs[0] if pvs else None) for pkg, pvs in quartet_pvs.items()
    }
    local_versions = quartet_pvs["sys-kernel/matrixos-kernel"]
    local_latest = local_versions[0] if local_versions else None
    quartet_aligned = len(set(quartet_latest.values())) == 1 and local_latest is not None

    resolved_gentoo = portage_env.resolve_gentoo_repo(repo_root, gentoo_repo)
    fw_report = check_linux_firmware(
        repo_root,
        resolved_gentoo if resolved_gentoo.is_dir() else None,
        arch=arch,
    )

    raw_output = (
        ls_remote_output
        if ls_remote_output is not None
        else fetch_upstream_tags_output(repo_url, tag_prefix=tag_prefix, timeout=timeout)
    )
    upstream_versions, ignored_tags = parse_ls_remote_tags(
        raw_output,
        tag_prefix=tag_prefix,
        exclude_prerelease=exclude_prerelease,
    )

    if not upstream_versions:
        return KernelUpdateReport(
            status="no_upstream_tags",
            repo_url=repo_url,
            tag_prefix=tag_prefix,
            local_latest=local_latest,
            local_versions=local_versions,
            quartet_aligned=quartet_aligned,
            quartet_latest=quartet_latest,
            upstream_latest=None,
            upstream_latest_tag=None,
            available_updates=[],
            ignored_tags=ignored_tags,
            linux_firmware=fw_report,
        )

    upstream_latest = upstream_versions[0]
    if local_latest is None:
        available = list(upstream_versions)
        status = "update_available"
    else:
        available = [v for v in upstream_versions if vercmp(v, local_latest) > 0]
        cmp_top = vercmp(upstream_latest, local_latest)
        if cmp_top > 0:
            status = "update_available"
        elif cmp_top == 0:
            status = "up_to_date"
        else:
            status = "ahead"

    return KernelUpdateReport(
        status=status,
        repo_url=repo_url,
        tag_prefix=tag_prefix,
        local_latest=local_latest,
        local_versions=local_versions,
        quartet_aligned=quartet_aligned,
        quartet_latest=quartet_latest,
        upstream_latest=upstream_latest,
        upstream_latest_tag=f"{tag_prefix}{upstream_latest}",
        available_updates=available,
        ignored_tags=ignored_tags,
        linux_firmware=fw_report,
    )


def format_report(report: KernelUpdateReport) -> str:
    fw = report.linux_firmware
    fw_summary = f"pinned >= {fw.pinned_version or '(none)'}"
    if fw.gentoo_stable or fw.gentoo_latest:
        fw_summary += (
            f" | Gentoo stable: {fw.gentoo_stable or '-'}"
            f", latest: {fw.gentoo_latest or '-'} ({fw.gentoo_latest_keyword or '-'})"
        )
    if fw.stable_update_available:
        fw_summary += " [STABLE UPDATE AVAILABLE]"
    elif fw.testing_update_available:
        fw_summary += " [~TESTING UPDATE AVAILABLE]"

    lines = [
        f"Upstream repo : {report.repo_url}",
        f"Local latest  : {report.local_latest or '(none)'}",
        f"Upstream tag  : {report.upstream_latest_tag or '(none)'} "
        f"(version: {report.upstream_latest or '-'})",
        f"Quartet sync  : {'aligned' if report.quartet_aligned else 'MISALIGNED'}",
        f"Status        : {report.status}",
        f"linux-firmware: {fw_summary}",
    ]
    if not report.quartet_aligned:
        lines.append("Quartet versions:")
        for pkg, ver in report.quartet_latest.items():
            lines.append(f"  - {pkg}: {ver or '(none)'}")
    if report.available_updates:
        lines.append(
            f"Newer version(s) ({len(report.available_updates)}): "
            + ", ".join(report.available_updates)
        )
    return "\n".join(lines)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    default_repo = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description=(
            "Check https://github.com/lxnay/matrixos-kernel for newer "
            "matrixos-<ver> tags and check sys-kernel/linux-firmware floor "
            "against Gentoo Portage."
        )
    )
    parser.add_argument(
        "--repo",
        type=Path,
        default=default_repo,
        help=f"Path to matrixos-overlay (default: {default_repo}).",
    )
    parser.add_argument(
        "--repo-url",
        default=DEFAULT_KERNEL_REPO_URL,
        help=f"Upstream kernel git repository URL (default: {DEFAULT_KERNEL_REPO_URL}).",
    )
    parser.add_argument(
        "--tag-prefix",
        default=DEFAULT_TAG_PREFIX,
        help=f"Upstream tag prefix (default: {DEFAULT_TAG_PREFIX!r}).",
    )
    parser.add_argument(
        "--gentoo-repo",
        type=Path,
        default=None,
        help="Optional Gentoo Portage tree path for linux-firmware checks (default: .cache/gentoo or /var/db/repos/gentoo).",
    )
    parser.add_argument(
        "--sync-gentoo",
        action="store_true",
        help="Force-refresh .cache/gentoo before checking sys-kernel/linux-firmware.",
    )
    parser.add_argument(
        "--no-sync-gentoo",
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
            f"Max Gentoo tree age in hours before auto-syncing .cache/gentoo "
            f"(default: {portage_env.DEFAULT_GENTOO_MAX_AGE_HOURS:g}h; with --sync-gentoo defaults to 0)."
        ),
    )
    parser.add_argument(
        "--arch",
        default="amd64",
        help="Target Portage arch for linux-firmware keyword checks (default: amd64).",
    )
    parser.add_argument(
        "--exclude-prerelease",
        action="store_true",
        help="Ignore Portage pre-release versions (_alpha, _beta, _pre, _rc).",
    )
    parser.add_argument(
        "--tags-file",
        type=Path,
        default=None,
        help="Read git ls-remote output from a file instead of querying the network (for testing).",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=30,
        help="Timeout in seconds for git ls-remote (default: 30).",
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
        help="Exit with code 2 if one or more newer upstream kernel tags are available.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    repo_root = args.repo.resolve()
    if not repo_root.is_dir():
        sys.stderr.write(f"Error: repository directory not found: {repo_root}\n")
        return 1

    effective_max_age = (
        args.max_age
        if args.max_age is not None
        else (0.0 if args.sync_gentoo else portage_env.DEFAULT_GENTOO_MAX_AGE_HOURS)
    )
    # Don't hit the network during offline --tags-file tests unless --sync-gentoo was explicit.
    no_sync = args.no_sync_gentoo or (args.tags_file is not None and not args.sync_gentoo)

    def _do_sync(target: Path) -> None:
        sync_mod = _load_sync_gentoo()
        sync_mod.sync_gentoo_tree(
            target,
            method=args.sync_method,
            max_age_hours=effective_max_age if args.sync_gentoo else 0.0,
            quiet=args.as_json,
        )

    try:
        gentoo_repo = portage_env.ensure_fresh_gentoo_repo(
            repo_root,
            args.gentoo_repo,
            force_sync=args.sync_gentoo,
            no_sync=no_sync,
            max_age_hours=effective_max_age,
            sync_fn=_do_sync,
            quiet=args.as_json,
        )
    except (RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        sys.stderr.write(f"Error syncing Gentoo Portage snapshot: {exc}\n")
        return 1

    ls_remote_output: str | None = None
    if args.tags_file is not None:
        try:
            ls_remote_output = args.tags_file.read_text(encoding="utf-8")
        except OSError as exc:
            sys.stderr.write(f"Error reading tags file {args.tags_file}: {exc}\n")
            return 1

    try:
        report = check_kernel_updates(
            repo_root,
            repo_url=args.repo_url,
            tag_prefix=args.tag_prefix,
            exclude_prerelease=args.exclude_prerelease,
            ls_remote_output=ls_remote_output,
            gentoo_repo=gentoo_repo,
            arch=args.arch,
            timeout=args.timeout,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
        sys.stderr.write(
            f"Error querying upstream tags from {args.repo_url}: {exc}\n"
        )
        return 1

    if args.as_json:
        print(json.dumps(asdict(report), indent=2))
    else:
        print(format_report(report))

    if args.fail_on_updates and report.status == "update_available":
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
