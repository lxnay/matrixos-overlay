"""Unit tests for matrixos-overlay Python maintenance scripts."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent


def _load_module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS_DIR / filename)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


clean_kernel = _load_module("clean_kernel", "clean-kernel.py")
check_updates = _load_module("check_updates", "check-upstream-updates.py")


def _write_ebuild(
    repo: Path, pkg: str, ver: str, content: str = 'EAPI=8\nKEYWORDS="amd64"\n'
) -> Path:
    pn = pkg.split("/", 1)[1]
    pkg_dir = repo / pkg
    pkg_dir.mkdir(parents=True, exist_ok=True)
    path = pkg_dir / f"{pn}-{ver}.ebuild"
    path.write_text(content, encoding="utf-8")
    return path


def _make_fake_ebuild_bin(bin_dir: Path, log_file: Path) -> None:
    """Create a fake 'ebuild' executable that records calls and writes a Manifest."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = bin_dir / "ebuild"
    script.write_text(
        "#!/bin/bash\n"
        "set -eu\n"
        f'printf "%s %s\\n" "$1" "$2" >> "{log_file}"\n'
        'pkg_dir="$(dirname "$1")"\n'
        'ls -1 "${pkg_dir}"/*.ebuild > "${pkg_dir}/Manifest"\n',
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class CleanKernelTests(unittest.TestCase):
    def _create_kernel_repo(self, root: Path, init_git: bool = False) -> None:
        versions_main = [
            "7.0.9",
            "7.0.9-r1",
            "7.3_rc1",
            "7.3",
            "7.3.1",
            "7.3.8",
            "7.3.8-r1",
            "7.3.10",
        ]
        versions_virtual = ["7.0.9", "7.3_rc1", "7.3", "7.3.1", "7.3.8", "7.3.10"]

        for pkg in (
            "sys-kernel/matrixos-kernel",
            "sys-kernel/matrixos-initramfs",
            "sys-kernel/matrixos-kconfig",
        ):
            for v in versions_main:
                extra = ""
                if pkg == "sys-kernel/matrixos-kernel":
                    extra = 'eapply "${FILESDIR}/${PN}-${PV}-local.patch"\n'
                    if v == "7.0.9-r1":
                        extra += 'eapply "${FILESDIR}/7.0.9-hotfixes/fix.patch"\n'
                if pkg == "sys-kernel/matrixos-kconfig":
                    extra = 'udev_dorules "${FILESDIR}"/*.rules\n'
                    if v.startswith("7.0."):
                        extra += 'doins "${FILESDIR}/old-only.config"\n'
                _write_ebuild(root, pkg, v, f'EAPI=8\nKEYWORDS="amd64"\n{extra}')
            (root / pkg / "Manifest").write_text("INITIAL\n", encoding="utf-8")

        # Add a .skel referencing a file so we verify .skel references are preserved.
        (root / "sys-kernel/matrixos-kconfig/matrixos-kconfig.skel").write_text(
            'doins "${FILESDIR}/skel-kept.conf"\n', encoding="utf-8"
        )

        for v in versions_virtual:
            _write_ebuild(root, "virtual/dist-kernel", v)
        (root / "virtual/dist-kernel/Manifest").write_text("INITIAL\n", encoding="utf-8")

        # Kernel files/: one orphaned subdir, one referenced by kept 7.3.10 via ${PN}-${PV}
        kfiles = root / "sys-kernel/matrixos-kernel/files"
        hotfix_dir = kfiles / "7.0.9-hotfixes"
        hotfix_dir.mkdir(parents=True, exist_ok=True)
        (hotfix_dir / "fix.patch").write_text("patch\n", encoding="utf-8")
        (kfiles / "matrixos-kernel-7.3.10-local.patch").write_text("kept\n", encoding="utf-8")
        (kfiles / "matrixos-kernel-7.0.9-local.patch").write_text("old\n", encoding="utf-8")

        # Kconfig files/: one kept via *.rules glob, one via .skel, one orphaned
        kc_files = root / "sys-kernel/matrixos-kconfig/files"
        kc_files.mkdir(parents=True, exist_ok=True)
        (kc_files / "90-udev.rules").write_text("RULE\n", encoding="utf-8")
        (kc_files / "skel-kept.conf").write_text("KEEP\n", encoding="utf-8")
        (kc_files / "old-only.config").write_text("CONFIG_FOO=y\n", encoding="utf-8")

        if init_git:
            subprocess.run(["git", "init", "-q"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=root, check=True)
            subprocess.run(["git", "add", "."], cwd=root, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "initial"], cwd=root, check=True)

    def test_portage_version_ranking_and_revision_pruning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._create_kernel_repo(root)

            kept_pvs, plans = clean_kernel.build_plan_keep_latest(
                root, clean_kernel.DEFAULT_KERNEL_PACKAGES, keep=3
            )
            # 7.3.10 > 7.3.8 > 7.3.1 > 7.3 > 7.3_rc1 > 7.0.9
            self.assertEqual(kept_pvs, ["7.3.10", "7.3.8", "7.3.1"])

            by_pkg = {p.pkg: p for p in plans}
            self.assertEqual(
                [e.pvr for e in by_pkg["sys-kernel/matrixos-kernel"].keep],
                ["7.3.10", "7.3.8-r1", "7.3.1"],
            )
            self.assertEqual(
                [e.pvr for e in by_pkg["sys-kernel/matrixos-kernel"].remove],
                ["7.3.8", "7.3", "7.3_rc1", "7.0.9-r1", "7.0.9"],
            )
            self.assertEqual(
                [e.pvr for e in by_pkg["virtual/dist-kernel"].keep],
                ["7.3.10", "7.3.8", "7.3.1"],
            )
            # 7.3.10 local patch is referenced via ${PN}-${PV}, while 7.0.9-hotfixes & 7.0.9 patch are orphaned
            self.assertEqual(
                [p.name for p in by_pkg["sys-kernel/matrixos-kernel"].orphan_files],
                ["7.0.9-hotfixes", "matrixos-kernel-7.0.9-local.patch"],
            )
            # *.rules and skel-kept.conf are preserved; old-only.config is orphaned
            self.assertEqual(
                [p.name for p in by_pkg["sys-kernel/matrixos-kconfig"].orphan_files],
                ["old-only.config"],
            )

    def test_keep_all_revisions_and_live_ebuild_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._create_kernel_repo(root)
            _write_ebuild(root, "sys-kernel/matrixos-kernel", "9999")

            kept_pvs, plans = clean_kernel.build_plan_keep_latest(
                root,
                clean_kernel.DEFAULT_KERNEL_PACKAGES,
                keep=2,
                keep_all_revisions=True,
            )
            self.assertEqual(kept_pvs, ["7.3.10", "7.3.8"])
            kplan = plans[0]
            self.assertEqual(
                [e.pvr for e in kplan.keep],
                ["9999", "7.3.10", "7.3.8-r1", "7.3.8"],
            )

    def test_explicit_version_matches_exact_pvr_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._create_kernel_repo(root)

            plans, unmatched = clean_kernel.build_plan_explicit_versions(
                root, clean_kernel.DEFAULT_KERNEL_PACKAGES, ["7.0.9"]
            )
            self.assertEqual(unmatched, set())
            kplan = plans[0]
            self.assertEqual([e.pvr for e in kplan.remove], ["7.0.9"])
            self.assertIn("7.0.9-r1", [e.pvr for e in kplan.keep])

            _, unmatched_bad = clean_kernel.build_plan_explicit_versions(
                root, clean_kernel.DEFAULT_KERNEL_PACKAGES, ["9.9.9"]
            )
            self.assertEqual(unmatched_bad, {"9.9.9"})

    def test_refuses_to_remove_all_ebuilds_in_package(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            eb = _write_ebuild(root, "sys-kernel/matrixos-kernel", "7.3.10")

            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = clean_kernel.main(
                    [
                        "--repo", str(root),
                        "--packages", "sys-kernel/matrixos-kernel",
                        "--no-git",
                        "--no-manifest",
                        "7.3.10",
                    ]
                )
            self.assertEqual(rc, 1)
            self.assertIn("refusing to remove all ebuilds", err.getvalue())
            self.assertTrue(eb.exists())

    def test_dry_run_and_git_execution_with_manifest_and_prune_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "repo"
            root.mkdir()
            self._create_kernel_repo(root, init_git=True)

            # Dry run makes zero changes
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = clean_kernel.main(
                    ["--repo", str(root), "--keep", "3", "--dry-run", "--prune-files"]
                )
            self.assertEqual(rc, 0)
            self.assertTrue((root / "sys-kernel/matrixos-kernel/matrixos-kernel-7.0.9.ebuild").exists())
            self.assertTrue((root / "sys-kernel/matrixos-kernel/files/7.0.9-hotfixes").exists())

            # Default execution leaves git index untouched (working-tree-only)
            fake_bin = tmp_path / "bin"
            log_file = tmp_path / "ebuild.log"
            _make_fake_ebuild_bin(fake_bin, log_file)
            old_path = os.environ.get("PATH", "")
            os.environ["PATH"] = f"{fake_bin}:{old_path}"
            try:
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = clean_kernel.main(
                        ["--repo", str(root), "--keep", "3", "--prune-files"]
                    )
            finally:
                os.environ["PATH"] = old_path

            self.assertEqual(rc, 0)
            self.assertFalse((root / "sys-kernel/matrixos-kernel/matrixos-kernel-7.0.9.ebuild").exists())
            self.assertFalse((root / "sys-kernel/matrixos-kernel/matrixos-kernel-7.3.8.ebuild").exists())
            self.assertTrue((root / "sys-kernel/matrixos-kernel/matrixos-kernel-7.3.8-r1.ebuild").exists())
            self.assertFalse((root / "sys-kernel/matrixos-kernel/files/7.0.9-hotfixes").exists())
            self.assertTrue((root / "sys-kernel/matrixos-kernel/files/matrixos-kernel-7.3.10-local.patch").exists())
            self.assertFalse((root / "sys-kernel/matrixos-kconfig/files/old-only.config").exists())
            self.assertTrue((root / "sys-kernel/matrixos-kconfig/files/90-udev.rules").exists())
            self.assertTrue((root / "sys-kernel/matrixos-kconfig/files/skel-kept.conf").exists())

            # ebuild manifest should be called exactly once per modified package (4 packages)
            calls = log_file.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(calls), 4)
            self.assertTrue(all(line.endswith(" manifest") for line in calls))

            # Default mode must NOT stage anything in git
            staged = subprocess.run(
                ["git", "diff", "--cached", "--name-only"],
                cwd=root,
                capture_output=True,
                text=True,
                check=True,
            ).stdout.splitlines()
            self.assertEqual(staged, [])

    def test_stage_flag_stages_removals_and_manifests_in_git(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "repo"
            root.mkdir()
            self._create_kernel_repo(root, init_git=True)

            fake_bin = tmp_path / "bin"
            log_file = tmp_path / "ebuild.log"
            _make_fake_ebuild_bin(fake_bin, log_file)
            old_path = os.environ.get("PATH", "")
            os.environ["PATH"] = f"{fake_bin}:{old_path}"
            try:
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = clean_kernel.main(
                        ["--repo", str(root), "--keep", "3", "--prune-files", "--stage"]
                    )
            finally:
                os.environ["PATH"] = old_path

            self.assertEqual(rc, 0)
            staged = subprocess.run(
                ["git", "diff", "--cached", "--name-only"],
                cwd=root,
                capture_output=True,
                text=True,
                check=True,
            ).stdout.splitlines()
            for pkg in clean_kernel.DEFAULT_KERNEL_PACKAGES:
                self.assertIn(f"{pkg}/Manifest", staged)

    def test_no_git_execution_removes_on_disk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._create_kernel_repo(root, init_git=False)

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = clean_kernel.main(
                    ["--repo", str(root), "--keep", "3", "--no-git", "--no-manifest"]
                )
            self.assertEqual(rc, 0)
            self.assertFalse((root / "sys-kernel/matrixos-kernel/matrixos-kernel-7.0.9.ebuild").exists())
            self.assertTrue((root / "sys-kernel/matrixos-kernel/matrixos-kernel-7.3.10.ebuild").exists())

    def test_error_handling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            err = io.StringIO()
            with redirect_stderr(err):
                rc = clean_kernel.main(["--repo", tmp, "--keep", "0"])
            self.assertEqual(rc, 1)

            err = io.StringIO()
            with redirect_stderr(err):
                rc = clean_kernel.main(["--repo", str(Path(tmp) / "missing")])
            self.assertEqual(rc, 1)


class CheckUpstreamUpdatesTests(unittest.TestCase):
    def _create_repos(self, base: Path) -> tuple[Path, Path]:
        overlay = base / "overlay"
        gentoo = base / "gentoo"
        overlay.mkdir()
        gentoo.mkdir()

        # 1. Outdated (~amd64 upstream, matching base ebuild, local patch file, live 9999 upstream)
        _write_ebuild(overlay, "media-video/pipewire", "1.6.9", 'EAPI=8\nKEYWORDS="amd64"\n')
        (overlay / "media-video/pipewire/files").mkdir(parents=True)
        (overlay / "media-video/pipewire/files/matrixos.patch").write_text("p\n")
        (overlay / "media-video/pipewire/files/shared.conf").write_text("s\n")
        _write_ebuild(gentoo, "media-video/pipewire", "1.6.9", 'EAPI=8\nKEYWORDS="amd64"\n')
        _write_ebuild(gentoo, "media-video/pipewire", "1.6.11", 'EAPI=8\nKEYWORDS="~amd64"\n')
        _write_ebuild(gentoo, "media-video/pipewire", "9999", 'EAPI=8\nKEYWORDS=""\n')
        (gentoo / "media-video/pipewire/files").mkdir(parents=True)
        (gentoo / "media-video/pipewire/files/shared.conf").write_text("s\n")
        (gentoo / "media-video/pipewire/files/upstream-new.patch").write_text("u\n")

        # 2. Outdated (stable amd64 upstream, _p suffix, KEYWORDS+= syntax)
        _write_ebuild(overlay, "sys-boot/shim", "16.1", 'EAPI=8\nKEYWORDS="amd64"\n')
        _write_ebuild(
            gentoo,
            "sys-boot/shim",
            "16.1_p8",
            'EAPI=8\nKEYWORDS=""\nKEYWORDS+=" amd64 arm64"\n',
        )

        # 3. Up to date (same version, upstream has unkeyworded and masked newer versions)
        _write_ebuild(overlay, "media-libs/mesa", "26.3.1", 'EAPI=8\nKEYWORDS="~amd64"\n')
        _write_ebuild(gentoo, "media-libs/mesa", "26.3.1", 'EAPI=8\nKEYWORDS="~amd64"\n')
        _write_ebuild(gentoo, "media-libs/mesa", "26.4.0", 'EAPI=8\nKEYWORDS=""\n')
        _write_ebuild(gentoo, "media-libs/mesa", "26.5.0", 'EAPI=8\nKEYWORDS="-amd64 ~arm64"\n')

        # 4. Ahead (overlay local revbump)
        _write_ebuild(overlay, "dev-util/ostree", "2025.7-r4", 'EAPI=8\nKEYWORDS="amd64"\n')
        _write_ebuild(gentoo, "dev-util/ostree", "2025.7", 'EAPI=8\nKEYWORDS="~amd64"\n')

        # 5. Overlay-only
        _write_ebuild(overlay, "app-admin/vector", "0.6.1", 'EAPI=8\nKEYWORDS="amd64"\n')

        # 6. Excluded by default (virtual/dist-kernel)
        _write_ebuild(overlay, "virtual/dist-kernel", "7.3.1", 'EAPI=8\nKEYWORDS="amd64"\n')
        _write_ebuild(gentoo, "virtual/dist-kernel", "7.3.5_p1", 'EAPI=8\nKEYWORDS="amd64"\n')

        return overlay, gentoo

    def test_detects_outdated_and_respects_keywords_and_exclusions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            overlay, gentoo = self._create_repos(Path(tmp))

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = check_updates.main(
                    [
                        "--overlay-repo", str(overlay),
                        "--gentoo-repo", str(gentoo),
                        "--json",
                        "--fail-on-updates",
                    ]
                )
            self.assertEqual(rc, 2)
            data = json.loads(buf.getvalue())
            self.assertEqual(data["outdated_count"], 2)
            pkgs = {p["package"]: p for p in data["packages"]}
            self.assertEqual(set(pkgs.keys()), {"media-video/pipewire", "sys-boot/shim"})
            self.assertEqual(pkgs["media-video/pipewire"]["gentoo_version"], "1.6.11")
            self.assertEqual(pkgs["media-video/pipewire"]["gentoo_keyword"], "~amd64")
            self.assertTrue(
                pkgs["media-video/pipewire"]["gentoo_base_ebuild"].endswith("pipewire-1.6.9.ebuild")
            )
            self.assertEqual(pkgs["media-video/pipewire"]["overlay_only_files"], ["matrixos.patch"])
            self.assertEqual(pkgs["media-video/pipewire"]["gentoo_only_files"], ["upstream-new.patch"])
            self.assertEqual(pkgs["media-video/pipewire"]["shared_files"], ["shared.conf"])
            self.assertEqual(pkgs["sys-boot/shim"]["gentoo_version"], "16.1_p8")
            self.assertEqual(pkgs["sys-boot/shim"]["gentoo_keyword"], "amd64")
            self.assertIsNone(pkgs["sys-boot/shim"]["gentoo_base_ebuild"])

    def test_stable_only_and_include_excluded_and_ignore_keywords(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            overlay, gentoo = self._create_repos(Path(tmp))

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = check_updates.main(
                    [
                        "--overlay-repo", str(overlay),
                        "--gentoo-repo", str(gentoo),
                        "--stable-only",
                        "--json",
                    ]
                )
            self.assertEqual(rc, 0)
            data = json.loads(buf.getvalue())
            self.assertEqual([p["package"] for p in data["packages"]], ["sys-boot/shim"])

            buf = io.StringIO()
            with redirect_stdout(buf):
                check_updates.main(
                    [
                        "--overlay-repo", str(overlay),
                        "--gentoo-repo", str(gentoo),
                        "--include-excluded",
                        "--json",
                        "virtual/dist-kernel",
                    ]
                )
            data = json.loads(buf.getvalue())
            self.assertEqual(data["outdated_count"], 1)
            self.assertEqual(data["packages"][0]["gentoo_version"], "7.3.5_p1")

            buf = io.StringIO()
            with redirect_stdout(buf):
                check_updates.main(
                    [
                        "--overlay-repo", str(overlay),
                        "--gentoo-repo", str(gentoo),
                        "--ignore-keywords",
                        "--json",
                        "media-libs/mesa",
                    ]
                )
            data = json.loads(buf.getvalue())
            self.assertEqual(data["outdated_count"], 1)
            self.assertEqual(data["packages"][0]["gentoo_version"], "26.5.0")

    def test_table_output_and_all_statuses_and_missing_repos(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            overlay, gentoo = self._create_repos(Path(tmp))

            # Table output for outdated packages
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = check_updates.main(
                    ["--overlay-repo", str(overlay), "--gentoo-repo", str(gentoo)]
                )
            self.assertEqual(rc, 0)
            out = buf.getvalue()
            self.assertIn("media-video/pipewire", out)
            self.assertIn("sys-boot/shim", out)
            self.assertIn("Found 2 package(s)", out)

            # Up-to-date message when scoped to up-to-date package
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = check_updates.main(
                    [
                        "--overlay-repo", str(overlay),
                        "--gentoo-repo", str(gentoo),
                        "--fail-on-updates",
                        "media-libs/mesa",
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertIn("up to date", buf.getvalue())

            # --all statuses
            buf = io.StringIO()
            with redirect_stdout(buf):
                check_updates.main(
                    [
                        "--overlay-repo", str(overlay),
                        "--gentoo-repo", str(gentoo),
                        "--all",
                        "--json",
                    ]
                )
            data = json.loads(buf.getvalue())
            statuses = {p["package"]: p["status"] for p in data["packages"]}
            self.assertEqual(statuses["media-video/pipewire"], "outdated")
            self.assertEqual(statuses["sys-boot/shim"], "outdated")
            self.assertEqual(statuses["media-libs/mesa"], "up_to_date")
            self.assertEqual(statuses["dev-util/ostree"], "ahead")
            self.assertEqual(statuses["app-admin/vector"], "overlay_only")
            self.assertEqual(statuses["virtual/dist-kernel"], "excluded")

            missing = check_updates.check_package(overlay, gentoo, "cat/does-not-exist")
            self.assertEqual(missing.status, "not_in_overlay")

            # Missing gentoo repo fails with code 1
            err = io.StringIO()
            with redirect_stderr(err):
                rc = check_updates.main(
                    [
                        "--overlay-repo", str(overlay),
                        "--gentoo-repo", str(Path(tmp) / "no-such-gentoo"),
                    ]
                )
            self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
