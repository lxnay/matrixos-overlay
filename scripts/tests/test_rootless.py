"""Unit tests for rootless Portage environment, runner, and Gentoo snapshot sync."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS_DIR))
import portage_env  # noqa: E402


def _load_module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS_DIR / filename)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


sync_gentoo = _load_module("sync_gentoo", "sync-gentoo.py")
check_updates = _load_module("check_updates_rootless", "check-upstream-updates.py")


def _make_fake_gentoo_tree(root: Path, version: str = "1.6.11") -> None:
    (root / "profiles" / "default" / "linux" / "amd64" / "23.0").mkdir(
        parents=True, exist_ok=True
    )
    (root / "profiles" / "repo_name").write_text("gentoo\n", encoding="utf-8")
    (root / "eclass").mkdir(exist_ok=True)
    pkg = root / "media-video" / "pipewire"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / f"pipewire-{version}.ebuild").write_text(
        'EAPI=8\nKEYWORDS="~amd64"\n', encoding="utf-8"
    )


class PortageEnvTests(unittest.TestCase):
    def test_resolve_gentoo_repo_prefers_local_cache_over_system(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            overlay = Path(tmp) / "overlay"
            overlay.mkdir()
            local_gentoo = portage_env.default_local_gentoo_repo(overlay)
            _make_fake_gentoo_tree(local_gentoo)

            resolved = portage_env.resolve_gentoo_repo(overlay)
            self.assertEqual(resolved, local_gentoo.resolve())

            explicit = Path(tmp) / "custom-gentoo"
            explicit.mkdir()
            self.assertEqual(
                portage_env.resolve_gentoo_repo(overlay, explicit), explicit.resolve()
            )

    def test_ensure_fresh_gentoo_repo_auto_syncs_when_stale(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            overlay = tmp_path / "overlay"
            overlay.mkdir()
            sys_gentoo = tmp_path / "system-gentoo"
            _make_fake_gentoo_tree(sys_gentoo)
            (sys_gentoo / "metadata").mkdir(exist_ok=True)
            # Mark system Gentoo as 3 days old via metadata/timestamp.x
            (sys_gentoo / "metadata/timestamp.x").write_text(
                "1000000000 Mon 01 Jan 2001 00:00:00 AM UTC\n", encoding="utf-8"
            )

            synced_targets: list[Path] = []

            def fake_sync(target: Path) -> None:
                synced_targets.append(target)
                _make_fake_gentoo_tree(target, version="1.6.15")

            # System repo is > 24h old and .cache/gentoo missing -> auto-syncs into .cache/gentoo
            res = portage_env.ensure_fresh_gentoo_repo(
                overlay,
                max_age_hours=24.0,
                sync_fn=fake_sync,
                quiet=True,
                system_gentoo_repo=sys_gentoo,
            )
            expected_local = portage_env.default_local_gentoo_repo(overlay).resolve()
            self.assertEqual(res, expected_local)
            self.assertEqual(synced_targets, [expected_local])

            # Second call sees fresh .cache/gentoo -> skips sync
            res2 = portage_env.ensure_fresh_gentoo_repo(
                overlay,
                max_age_hours=24.0,
                sync_fn=fake_sync,
                quiet=True,
                system_gentoo_repo=sys_gentoo,
            )
            self.assertEqual(res2, expected_local)
            self.assertEqual(len(synced_targets), 1)

            # If auto-sync fails offline, falls back to existing stale repo cleanly
            (expected_local / portage_env.SYNC_STAMP_FILE).write_text("1000000000\n", encoding="utf-8")

            def failing_sync(_target: Path) -> None:
                raise RuntimeError("offline")

            res3 = portage_env.ensure_fresh_gentoo_repo(
                overlay,
                max_age_hours=24.0,
                sync_fn=failing_sync,
                quiet=True,
                system_gentoo_repo=sys_gentoo,
            )
            self.assertEqual(res3, expected_local)

            # If system repo IS fresh (<24h) and local cache is missing, uses system repo without syncing
            overlay2 = tmp_path / "overlay2"
            overlay2.mkdir()
            fresh_sys = tmp_path / "fresh-sys-gentoo"
            _make_fake_gentoo_tree(fresh_sys)
            calls2: list[Path] = []
            res4 = portage_env.ensure_fresh_gentoo_repo(
                overlay2,
                max_age_hours=24.0,
                sync_fn=lambda p: calls2.append(p),
                quiet=True,
                system_gentoo_repo=fresh_sys,
            )
            self.assertEqual(res4, fresh_sys)
            self.assertEqual(calls2, [])

    def test_prepare_rootless_env_creates_configs_and_vars(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            overlay = Path(tmp) / "overlay"
            (overlay / "profiles").mkdir(parents=True)
            (overlay / "profiles" / "repo_name").write_text("matrixos\n", encoding="utf-8")
            gentoo = Path(tmp) / "gentoo"
            _make_fake_gentoo_tree(gentoo)

            env = portage_env.prepare_rootless_env(overlay, gentoo)
            cache = overlay.resolve() / ".cache"

            self.assertEqual(env["DISTDIR"], str(cache / "distfiles"))
            self.assertEqual(env["PORTAGE_TMPDIR"], str(cache / "tmp"))
            self.assertEqual(env["PORTAGE_CONFIGROOT"], str(cache / "portage-config"))
            self.assertEqual(env["XDG_CONFIG_HOME"], str(cache / "pkgcore-config"))
            self.assertEqual(env["XDG_CACHE_HOME"], str(cache / "xdg-cache"))
            self.assertIn("-userpriv", env["FEATURES"])
            self.assertIn(f"location = {gentoo.resolve()}", env["PORTAGE_REPOSITORIES"])
            self.assertIn(f"location = {overlay.resolve()}", env["PORTAGE_REPOSITORIES"])

            profile_link = cache / "portage-config/etc/portage/make.profile"
            self.assertTrue(profile_link.is_symlink())
            self.assertTrue(profile_link.resolve().is_dir())

            pkgcore_conf = (cache / "pkgcore-config/pkgcore/pkgcore.conf").read_text(
                encoding="utf-8"
            )
            self.assertIn("[conf:gentoo]", pkgcore_conf)
            self.assertIn("[conf:matrixos]", pkgcore_conf)
            self.assertIn(f"location = {gentoo.resolve()}", pkgcore_conf)

    def test_portage_run_executes_command_with_rootless_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            overlay = Path(tmp) / "overlay"
            (overlay / "profiles").mkdir(parents=True)
            (overlay / "profiles" / "repo_name").write_text("matrixos\n", encoding="utf-8")
            gentoo = Path(tmp) / "gentoo"
            _make_fake_gentoo_tree(gentoo)

            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "portage-run.py"),
                    "--repo",
                    str(overlay),
                    "--gentoo-repo",
                    str(gentoo),
                    "--",
                    sys.executable,
                    "-c",
                    "import json, os; print(json.dumps({k: os.environ[k] for k in ('DISTDIR', 'PORTAGE_CONFIGROOT', 'XDG_CONFIG_HOME')}))",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            env_out = json.loads(proc.stdout)
            self.assertTrue(env_out["DISTDIR"].endswith("/.cache/distfiles"))
            self.assertTrue(env_out["PORTAGE_CONFIGROOT"].endswith("/.cache/portage-config"))
            self.assertTrue(env_out["XDG_CONFIG_HOME"].endswith("/.cache/pkgcore-config"))


class SyncGentooTests(unittest.TestCase):
    def test_sync_via_git_initial_incremental_and_max_age(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            upstream = tmp_path / "upstream-git"
            _make_fake_gentoo_tree(upstream, version="1.6.10")
            subprocess.run(["git", "init", "-q"], cwd=upstream, check=True)
            subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=upstream, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=upstream, check=True)
            subprocess.run(["git", "add", "."], cwd=upstream, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "v1"], cwd=upstream, check=True)

            target = tmp_path / "cache" / "gentoo"
            used = sync_gentoo.sync_gentoo_tree(
                target, method="git", git_uri=upstream.as_uri(), quiet=True
            )
            self.assertEqual(used, "git")
            self.assertTrue((target / "media-video/pipewire/pipewire-1.6.10.ebuild").is_file())

            # Fresh snapshot skipped when max_age_hours > 0
            used_cached = sync_gentoo.sync_gentoo_tree(
                target, method="auto", git_uri=upstream.as_uri(), max_age_hours=24, quiet=True
            )
            self.assertEqual(used_cached, "cached")

            # Push a new version to upstream and verify incremental auto sync picks git & updates
            (upstream / "media-video/pipewire/pipewire-1.6.11.ebuild").write_text(
                'EAPI=8\nKEYWORDS="~amd64"\n', encoding="utf-8"
            )
            subprocess.run(["git", "add", "."], cwd=upstream, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "v2"], cwd=upstream, check=True)

            used2 = sync_gentoo.sync_gentoo_tree(
                target, method="auto", git_uri=upstream.as_uri(), max_age_hours=0, quiet=True
            )
            self.assertEqual(used2, "git")
            self.assertTrue((target / "media-video/pipewire/pipewire-1.6.11.ebuild").is_file())

    def test_sync_via_rsync_local(self) -> None:
        if not shutil.which("rsync"):
            self.skipTest("rsync not installed")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            upstream = tmp_path / "upstream-rsync"
            _make_fake_gentoo_tree(upstream, version="1.6.12")
            target = tmp_path / "cache" / "gentoo"

            used = sync_gentoo.sync_gentoo_tree(
                target, method="rsync", rsync_uri=str(upstream), quiet=True
            )
            self.assertEqual(used, "rsync")
            self.assertTrue((target / "media-video/pipewire/pipewire-1.6.12.ebuild").is_file())
            self.assertTrue((target / sync_gentoo.SYNC_STAMP_FILE).is_file())

    def test_sync_via_tarball_local_file_uri(self) -> None:
        if not shutil.which("curl"):
            self.skipTest("curl not installed")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src = tmp_path / "portage"
            _make_fake_gentoo_tree(src, version="1.6.13")
            archive = tmp_path / "portage-latest.tar.xz"
            with tarfile.open(archive, "w:xz") as tf:
                tf.add(src, arcname="portage")

            target = tmp_path / "cache" / "gentoo"
            used = sync_gentoo.sync_gentoo_tree(
                target,
                method="tarball",
                tarball_uri=archive.as_uri(),
                quiet=True,
            )
            self.assertEqual(used, "tarball")
            self.assertTrue((target / "media-video/pipewire/pipewire-1.6.13.ebuild").is_file())

    def test_dry_run_does_not_create_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "cache" / "gentoo"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = sync_gentoo.main(["--target", str(target), "--method", "git", "--dry-run"])
            self.assertEqual(rc, 0)
            self.assertIn("[DRY-RUN]", buf.getvalue())
            self.assertFalse(target.exists())

    def test_check_updates_uses_local_cache_gentoo_automatically(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            overlay = Path(tmp) / "overlay"
            (overlay / "media-video/pipewire").mkdir(parents=True)
            (overlay / "media-video/pipewire/pipewire-1.6.9.ebuild").write_text(
                'EAPI=8\nKEYWORDS="amd64"\n', encoding="utf-8"
            )
            local_gentoo = portage_env.default_local_gentoo_repo(overlay)
            _make_fake_gentoo_tree(local_gentoo, version="1.6.11")

            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = check_updates.main(["--overlay-repo", str(overlay), "--json"])
            self.assertEqual(rc, 0)
            data = json.loads(out.getvalue())
            self.assertEqual(data["gentoo_repo"], str(local_gentoo.resolve()))
            self.assertEqual(data["outdated_count"], 1)
            self.assertEqual(data["packages"][0]["gentoo_version"], "1.6.11")


if __name__ == "__main__":
    unittest.main()
