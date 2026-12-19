"""Unit tests for matrixos-overlay maintenance scripts."""

from __future__ import annotations

import importlib.util
import io
import json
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


class CleanKernelTests(unittest.TestCase):
    def _create_kernel_repo(self, root: Path, init_git: bool = False) -> None:
        versions_main = ["7.0.9", "7.0.9-r1", "7.3", "7.3.1", "7.3.8", "7.3.8-r1", "7.3.10"]
        versions_virtual = ["7.0.9", "7.3", "7.3.1", "7.3.8", "7.3.10"]

        for pkg in (
            "sys-kernel/matrixos-kernel",
            "sys-kernel/matrixos-initramfs",
            "sys-kernel/matrixos-kconfig",
        ):
            for v in versions_main:
                extra = ""
                if pkg == "sys-kernel/matrixos-kernel" and v == "7.0.9-r1":
                    extra = 'eapply "${FILESDIR}/7.0.9-hotfixes/fix.patch"\n'
                if pkg == "sys-kernel/matrixos-kconfig":
                    extra = 'udev_dorules "${FILESDIR}"/*.rules\n'
                    if v.startswith("7.0."):
                        extra += 'doins "${FILESDIR}/old-only.config"\n'
                _write_ebuild(root, pkg, v, f'EAPI=8\nKEYWORDS="amd64"\n{extra}')

        for v in versions_virtual:
            _write_ebuild(root, "virtual/dist-kernel", v)

        # Kernel files/: one orphaned subdir
        hotfix_dir = root / "sys-kernel/matrixos-kernel/files/7.0.9-hotfixes"
        hotfix_dir.mkdir(parents=True, exist_ok=True)
        (hotfix_dir / "fix.patch").write_text("patch\n", encoding="utf-8")

        # Kconfig files/: one kept via *.rules glob, one orphaned
        kc_files = root / "sys-kernel/matrixos-kconfig/files"
        kc_files.mkdir(parents=True, exist_ok=True)
        (kc_files / "90-udev.rules").write_text("RULE\n", encoding="utf-8")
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
            # 7.3.10 > 7.3.8 > 7.3.1 > 7.3 > 7.0.9 (Portage order, not lexicographical)
            self.assertEqual(kept_pvs, ["7.3.10", "7.3.8", "7.3.1"])

            by_pkg = {p.pkg: p for p in plans}
            # For matrixos-kernel, 7.3.8-r1 supersedes 7.3.8
            self.assertEqual(
                [e.pvr for e in by_pkg["sys-kernel/matrixos-kernel"].keep],
                ["7.3.10", "7.3.8-r1", "7.3.1"],
            )
            self.assertEqual(
                [e.pvr for e in by_pkg["sys-kernel/matrixos-kernel"].remove],
                ["7.3.8", "7.3", "7.0.9-r1", "7.0.9"],
            )
            # For virtual/dist-kernel, 7.3.8 (no -r1) is kept in lockstep
            self.assertEqual(
                [e.pvr for e in by_pkg["virtual/dist-kernel"].keep],
                ["7.3.10", "7.3.8", "7.3.1"],
            )
            # Orphan detection respects *.rules glob and flags old-only.config + 7.0.9-hotfixes
            self.assertEqual(
                [p.name for p in by_pkg["sys-kernel/matrixos-kernel"].orphan_files],
                ["7.0.9-hotfixes"],
            )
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

    def test_dry_run_and_git_execution_with_prune_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._create_kernel_repo(root, init_git=True)

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = clean_kernel.main(
                    ["--repo", str(root), "--keep", "3", "--dry-run", "--prune-files"]
                )
            self.assertEqual(rc, 0)
            self.assertTrue((root / "sys-kernel/matrixos-kernel/matrixos-kernel-7.0.9.ebuild").exists())
            self.assertTrue((root / "sys-kernel/matrixos-kernel/files/7.0.9-hotfixes").exists())

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = clean_kernel.main(
                    ["--repo", str(root), "--keep", "3", "--prune-files", "--no-manifest"]
                )
            self.assertEqual(rc, 0)
            self.assertFalse((root / "sys-kernel/matrixos-kernel/matrixos-kernel-7.0.9.ebuild").exists())
            self.assertFalse((root / "sys-kernel/matrixos-kernel/matrixos-kernel-7.3.8.ebuild").exists())
            self.assertTrue((root / "sys-kernel/matrixos-kernel/matrixos-kernel-7.3.8-r1.ebuild").exists())
            self.assertFalse((root / "sys-kernel/matrixos-kernel/files/7.0.9-hotfixes").exists())
            self.assertFalse((root / "sys-kernel/matrixos-kconfig/files/old-only.config").exists())
            self.assertTrue((root / "sys-kernel/matrixos-kconfig/files/90-udev.rules").exists())

    def test_rejects_invalid_keep(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            err = io.StringIO()
            with redirect_stderr(err):
                rc = clean_kernel.main(["--repo", tmp, "--keep", "0"])
            self.assertEqual(rc, 1)


class CheckUpstreamUpdatesTests(unittest.TestCase):
    def _create_repos(self, base: Path) -> tuple[Path, Path]:
        overlay = base / "overlay"
        gentoo = base / "gentoo"
        overlay.mkdir()
        gentoo.mkdir()

        # 1. Outdated (~amd64 upstream, matching base ebuild, local patch file)
        _write_ebuild(overlay, "media-video/pipewire", "1.6.9", 'EAPI=8\nKEYWORDS="amd64"\n')
        (overlay / "media-video/pipewire/files").mkdir(parents=True)
        (overlay / "media-video/pipewire/files/matrixos.patch").write_text("p\n")
        _write_ebuild(gentoo, "media-video/pipewire", "1.6.9", 'EAPI=8\nKEYWORDS="amd64"\n')
        _write_ebuild(gentoo, "media-video/pipewire", "1.6.11", 'EAPI=8\nKEYWORDS="~amd64"\n')
        _write_ebuild(gentoo, "media-video/pipewire", "9999", 'EAPI=8\nKEYWORDS=""\n')

        # 2. Outdated (stable amd64 upstream, _p suffix)
        _write_ebuild(overlay, "sys-boot/shim", "16.1", 'EAPI=8\nKEYWORDS="amd64"\n')
        _write_ebuild(gentoo, "sys-boot/shim", "16.1_p8", 'EAPI=8\nKEYWORDS="amd64"\n')

        # 3. Up to date (same version, upstream has unkeyworded newer version which should be ignored)
        _write_ebuild(overlay, "media-libs/mesa", "26.3.1", 'EAPI=8\nKEYWORDS="~amd64"\n')
        _write_ebuild(gentoo, "media-libs/mesa", "26.3.1", 'EAPI=8\nKEYWORDS="~amd64"\n')
        _write_ebuild(gentoo, "media-libs/mesa", "26.4.0", 'EAPI=8\nKEYWORDS=""\n')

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
            self.assertTrue(pkgs["media-video/pipewire"]["gentoo_base_ebuild"].endswith("pipewire-1.6.9.ebuild"))
            self.assertEqual(pkgs["media-video/pipewire"]["overlay_only_files"], ["matrixos.patch"])
            self.assertEqual(pkgs["sys-boot/shim"]["gentoo_version"], "16.1_p8")
            self.assertIsNone(pkgs["sys-boot/shim"]["gentoo_base_ebuild"])

    def test_stable_only_filters_testing_versions(self) -> None:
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

    def test_all_statuses_and_missing_package(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            overlay, gentoo = self._create_repos(Path(tmp))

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


if __name__ == "__main__":
    unittest.main()
