#!/usr/bin/env python3
"""Rootless Portage & pkgcore environment setup for matrixos-overlay.

Builds self-contained config, distfiles, tmp, and pkgcore directories under
`<repo_root>/.cache/` so `ebuild ... manifest`, `ebuild ... prepare`, and
`pkgcheck scan` run cleanly without root privileges or mutating `/etc/portage`
or `/var/db/repos/gentoo`.
"""

from __future__ import annotations

import email.utils
import grp
import os
import pwd
import sys
import time
from pathlib import Path
from typing import Mapping

SYSTEM_GENTOO_REPO = Path("/var/db/repos/gentoo")
DEFAULT_CACHE_DIRNAME = ".cache"
DEFAULT_PROFILE_REL = "default/linux/amd64/23.0"
DEFAULT_GENTOO_MAX_AGE_HOURS = 24.0
SYNC_STAMP_FILE = ".matrixos-last-sync"
ROOTLESS_FEATURES = (
    "-sandbox -usersandbox -userpriv -userfetch -pid-sandbox -network-sandbox"
)


def default_cache_root(repo_root: Path) -> Path:
    return repo_root / DEFAULT_CACHE_DIRNAME


def default_local_gentoo_repo(repo_root: Path) -> Path:
    return default_cache_root(repo_root) / "gentoo"


def is_valid_gentoo_repo(path: Path) -> bool:
    """Return True if path looks like a populated Gentoo Portage tree."""
    return (path / "profiles" / "repo_name").is_file() or (path / "eclass").is_dir()


def gentoo_repo_timestamp(gentoo_repo: Path) -> float | None:
    """Return Unix epoch seconds of the Gentoo tree's last sync/snapshot, or None."""
    if not is_valid_gentoo_repo(gentoo_repo):
        return None

    stamp = gentoo_repo / SYNC_STAMP_FILE
    if stamp.is_file():
        try:
            return float(stamp.read_text(encoding="utf-8").strip().split()[0])
        except (OSError, ValueError, IndexError):
            try:
                return stamp.stat().st_mtime
            except OSError:
                pass

    ts_x = gentoo_repo / "metadata" / "timestamp.x"
    if ts_x.is_file():
        try:
            return float(ts_x.read_text(encoding="utf-8").strip().split()[0])
        except (OSError, ValueError, IndexError):
            pass

    ts_chk = gentoo_repo / "metadata" / "timestamp.chk"
    if ts_chk.is_file():
        try:
            dt = email.utils.parsedate_to_datetime(
                ts_chk.read_text(encoding="utf-8").strip()
            )
            return dt.timestamp()
        except (OSError, ValueError, TypeError):
            pass

    repo_name = gentoo_repo / "profiles" / "repo_name"
    if repo_name.is_file():
        try:
            return repo_name.stat().st_mtime
        except OSError:
            pass
    try:
        return (gentoo_repo / "eclass").stat().st_mtime
    except OSError:
        return None


def gentoo_repo_age_hours(
    gentoo_repo: Path,
    *,
    now: float | None = None,
) -> float | None:
    """Return age of gentoo_repo in hours, or None if missing/invalid."""
    ts = gentoo_repo_timestamp(gentoo_repo)
    if ts is None:
        return None
    ref = time.time() if now is None else now
    return max(0.0, (ref - ts) / 3600.0)


def is_gentoo_repo_fresh(
    gentoo_repo: Path,
    max_age_hours: float = DEFAULT_GENTOO_MAX_AGE_HOURS,
    *,
    now: float | None = None,
) -> bool:
    """Return True if gentoo_repo exists and is at most `max_age_hours` old."""
    if max_age_hours <= 0:
        return False
    age = gentoo_repo_age_hours(gentoo_repo, now=now)
    return age is not None and age <= max_age_hours


def resolve_gentoo_repo(
    repo_root: Path,
    explicit_gentoo_repo: Path | None = None,
) -> Path:
    """Choose the Gentoo Portage tree path.

    Priority:
      1. Explicit override (`--gentoo-repo` / `MATRIXOS_GENTOO_REPO`)
      2. Local rootless snapshot (`<repo_root>/.cache/gentoo`) if present
      3. System Gentoo tree (`/var/db/repos/gentoo`) if present
      4. Local snapshot path (so callers/syncers know where to create it)
    """
    if explicit_gentoo_repo is not None:
        return explicit_gentoo_repo.resolve()

    env_override = os.environ.get("MATRIXOS_GENTOO_REPO")
    if env_override:
        return Path(env_override).resolve()

    local_repo = default_local_gentoo_repo(repo_root)
    if is_valid_gentoo_repo(local_repo):
        return local_repo

    if is_valid_gentoo_repo(SYSTEM_GENTOO_REPO):
        return SYSTEM_GENTOO_REPO

    return local_repo


def ensure_fresh_gentoo_repo(
    repo_root: Path,
    explicit_gentoo_repo: Path | None = None,
    *,
    force_sync: bool = False,
    no_sync: bool = False,
    max_age_hours: float = DEFAULT_GENTOO_MAX_AGE_HOURS,
    sync_fn=None,
    quiet: bool = False,
    system_gentoo_repo: Path = SYSTEM_GENTOO_REPO,
) -> Path:
    """Resolve a Gentoo tree, auto-syncing `.cache/gentoo` when stale (>1 day).

    Behavior:
      - If `explicit_gentoo_repo` is given and `force_sync` is False, return it directly.
      - If `force_sync` is True, sync into explicit repo or `.cache/gentoo` (raising on error).
      - Otherwise (default):
        1. If `.cache/gentoo` is fresh (`<= max_age_hours`), use it.
        2. Else if `system_gentoo_repo` (`/var/db/repos/gentoo`) is fresh (`<= max_age_hours`), use it.
        3. Else if not `no_sync` and `sync_fn` is provided, attempt to populate/refresh
           `.cache/gentoo` via `sync_fn`. On failure (e.g. offline), warn and fall back
           to any existing stale `.cache/gentoo` or `system_gentoo_repo`.
    """
    repo_root = repo_root.resolve()
    local_repo = default_local_gentoo_repo(repo_root)

    if force_sync:
        target = (
            explicit_gentoo_repo.resolve()
            if explicit_gentoo_repo is not None
            else local_repo
        )
        if sync_fn is None:
            raise RuntimeError("Sync requested but no sync function was provided")
        sync_fn(target)
        return target

    if explicit_gentoo_repo is not None:
        return explicit_gentoo_repo.resolve()

    env_override = os.environ.get("MATRIXOS_GENTOO_REPO")
    if env_override:
        return Path(env_override).resolve()

    if is_gentoo_repo_fresh(local_repo, max_age_hours):
        return local_repo

    if is_gentoo_repo_fresh(system_gentoo_repo, max_age_hours):
        return system_gentoo_repo

    if not no_sync and sync_fn is not None:
        if not quiet:
            sys_age = gentoo_repo_age_hours(system_gentoo_repo)
            local_age = gentoo_repo_age_hours(local_repo)
            if local_age is not None:
                reason = f"local {local_repo} is {local_age:.1f}h old"
            elif sys_age is not None:
                reason = (
                    f"{local_repo} missing and {system_gentoo_repo} is "
                    f"{sys_age / 24.0:.1f}d old (> {max_age_hours:g}h)"
                )
            else:
                reason = "no fresh Gentoo Portage tree found"
            print(
                f"Auto-syncing rootless Gentoo snapshot into {local_repo} ({reason})...",
                file=sys.stderr,
            )
        try:
            sync_fn(local_repo)
            return local_repo
        except Exception as exc:
            fallback = (
                local_repo
                if is_valid_gentoo_repo(local_repo)
                else (system_gentoo_repo if is_valid_gentoo_repo(system_gentoo_repo) else None)
            )
            if fallback is not None:
                if not quiet:
                    print(
                        f"Warning: auto-sync into {local_repo} failed ({exc}); "
                        f"falling back to stale {fallback}.",
                        file=sys.stderr,
                    )
                return fallback
            raise

    if is_valid_gentoo_repo(local_repo):
        return local_repo
    if is_valid_gentoo_repo(system_gentoo_repo):
        return system_gentoo_repo
    return local_repo


def _find_profile_path(gentoo_repo: Path) -> Path | None:
    """Find a valid amd64 profile inside gentoo_repo for Portage & pkgcore."""
    candidates = (
        gentoo_repo / "profiles" / DEFAULT_PROFILE_REL / "systemd",
        gentoo_repo / "profiles" / DEFAULT_PROFILE_REL,
    )
    for cand in candidates:
        if cand.is_dir():
            return cand

    profiles_dir = gentoo_repo / "profiles" / "default" / "linux" / "amd64"
    if profiles_dir.is_dir():
        for entry in sorted(profiles_dir.iterdir(), reverse=True):
            if entry.is_dir():
                return entry
    return None


def _current_user_and_group() -> tuple[str, str]:
    try:
        user = pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        user = os.environ.get("USER", "nobody")
    try:
        group = grp.getgrgid(os.getgid()).gr_name
    except KeyError:
        group = "users"
    return user, group


def _read_repo_name(repo_root: Path) -> str:
    repo_name_file = repo_root / "profiles" / "repo_name"
    if repo_name_file.is_file():
        name = repo_name_file.read_text(encoding="utf-8").strip()
        if name:
            return name
    return "matrixos"


def prepare_rootless_env(
    repo_root: Path,
    gentoo_repo: Path | None = None,
    *,
    cache_root: Path | None = None,
    base_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Create local .cache dirs/configs and return a rootless Portage/pkgcore env dict."""
    repo_root = repo_root.resolve()
    resolved_gentoo = resolve_gentoo_repo(repo_root, gentoo_repo)
    cache_dir = (cache_root or default_cache_root(repo_root)).resolve()

    distdir = cache_dir / "distfiles"
    tmpdir = cache_dir / "tmp"
    cfg_root = cache_dir / "portage-config"
    etc_portage = cfg_root / "etc" / "portage"
    repos_conf_dir = etc_portage / "repos.conf"
    xdg_config = cache_dir / "pkgcore-config"
    pkgcore_dir = xdg_config / "pkgcore"
    xdg_cache = cache_dir / "xdg-cache"
    vdb_dir = cache_dir / "vdb"

    for d in (
        distdir,
        tmpdir,
        repos_conf_dir,
        pkgcore_dir,
        xdg_cache,
        vdb_dir,
    ):
        d.mkdir(parents=True, exist_ok=True)

    overlay_name = _read_repo_name(repo_root)
    repos_conf = (
        "[DEFAULT]\n"
        "main-repo = gentoo\n"
        "\n"
        "[gentoo]\n"
        f"location = {resolved_gentoo}\n"
        "\n"
        f"[{overlay_name}]\n"
        f"location = {repo_root}\n"
    )
    (repos_conf_dir / "repos.conf").write_text(repos_conf, encoding="utf-8")

    make_conf = (
        f'DISTDIR="{distdir}"\n'
        f'PORTAGE_TMPDIR="{tmpdir}"\n'
        f'FEATURES="{ROOTLESS_FEATURES}"\n'
    )
    (etc_portage / "make.conf").write_text(make_conf, encoding="utf-8")

    profile_path = _find_profile_path(resolved_gentoo)
    profile_link = etc_portage / "make.profile"
    if profile_path is not None:
        if profile_link.is_symlink() or profile_link.exists():
            profile_link.unlink()
        profile_link.symlink_to(profile_path)

    profile_rel = (
        str(profile_path.relative_to(resolved_gentoo / "profiles"))
        if profile_path is not None
        else DEFAULT_PROFILE_REL
    )
    pkgcore_conf = (
        "[conf:gentoo]\n"
        "class = pkgcore.ebuild.repo_objs.RepoConfig\n"
        "config_name = gentoo\n"
        f"location = {resolved_gentoo}\n"
        "default = true\n"
        "\n"
        "[gentoo]\n"
        "class = pkgcore.ebuild.repository.tree\n"
        "repo_config = conf:gentoo\n"
        "default = true\n"
        "\n"
        f"[conf:{overlay_name}]\n"
        "class = pkgcore.ebuild.repo_objs.RepoConfig\n"
        f"config_name = {overlay_name}\n"
        f"location = {repo_root}\n"
        "\n"
        f"[{overlay_name}]\n"
        "class = pkgcore.ebuild.repository.tree\n"
        f"repo_config = conf:{overlay_name}\n"
        "\n"
        "[vdb]\n"
        "class = pkgcore.vdb.ondisk.tree\n"
        f"location = {vdb_dir}\n"
        "\n"
        "[profile]\n"
        "class = pkgcore.ebuild.profiles.OnDiskProfile\n"
        f"basepath = {resolved_gentoo / 'profiles'}\n"
        f"profile = {profile_rel}\n"
        "\n"
        "[livefs]\n"
        "class = pkgcore.ebuild.domain.domain\n"
        "default = true\n"
        "root = /\n"
        "profile = profile\n"
        f"repos = gentoo {overlay_name}\n"
        "vdb = vdb\n"
    )
    (pkgcore_dir / "pkgcore.conf").write_text(pkgcore_conf, encoding="utf-8")

    user, group = _current_user_and_group()
    env = dict(os.environ if base_env is None else base_env)
    env.update(
        {
            "PORTAGE_CONFIGROOT": str(cfg_root),
            "PORTAGE_REPOSITORIES": repos_conf,
            "DISTDIR": str(distdir),
            "PORTAGE_TMPDIR": str(tmpdir),
            "PORTAGE_USERNAME": user,
            "PORTAGE_GRPNAME": group,
            "FEATURES": ROOTLESS_FEATURES,
            "XDG_CONFIG_HOME": str(xdg_config),
            "XDG_CACHE_HOME": str(xdg_cache),
        }
    )
    return env
