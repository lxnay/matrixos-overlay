"""Unit tests for scripts/check-kernel-updates.py."""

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


check_kernel = _load_module("check_kernel_updates", "check-kernel-updates.py")


def _create_quartet(
    root: Path,
    versions: list[str],
    *,
    virtual_versions: list[str] | None = None,
) -> None:
    for pkg in (
        "sys-kernel/matrixos-kernel",
        "sys-kernel/matrixos-initramfs",
        "sys-kernel/matrixos-kconfig",
    ):
        pn = pkg.split("/", 1)[1]
        d = root / pkg
        d.mkdir(parents=True, exist_ok=True)
        for v in versions:
            (d / f"{pn}-{v}.ebuild").write_text('EAPI=8\nKEYWORDS="amd64"\n', encoding="utf-8")

    vd = root / "virtual/dist-kernel"
    vd.mkdir(parents=True, exist_ok=True)
    for v in (virtual_versions if virtual_versions is not None else versions):
        (vd / f"dist-kernel-{v}.ebuild").write_text('EAPI=8\nKEYWORDS="amd64"\n', encoding="utf-8")


class CheckKernelUpdatesTests(unittest.TestCase):
    def test_parse_ls_remote_tags_portage_order_and_filtering(self) -> None:
        raw = "\n".join(
            [
                "aaa\trefs/tags/matrixos-7.3",
                "bbb\trefs/tags/matrixos-7.3.8",
                "ccc\trefs/tags/matrixos-7.3.10",
                "ddd\trefs/tags/matrixos-7.3.10^{}",
                "eee\trefs/tags/matrixos-7.4_rc1",
                "fff\trefs/tags/matrixos-7.4-rc1",
                "ggg\trefs/tags/matrixos-badtag",
                "hhh\trefs/tags/unrelated-9.9.9",
            ]
        )
        valid, ignored = check_kernel.parse_ls_remote_tags(raw)
        self.assertEqual(valid, ["7.4_rc1", "7.3.10", "7.3.8", "7.3"])
        self.assertEqual(ignored, ["matrixos-7.4-rc1", "matrixos-badtag"])

        valid_no_pre, ignored_no_pre = check_kernel.parse_ls_remote_tags(
            raw, exclude_prerelease=True
        )
        self.assertEqual(valid_no_pre, ["7.3.10", "7.3.8", "7.3"])
        self.assertIn("matrixos-7.4_rc1", ignored_no_pre)

    def test_detects_updates_up_to_date_and_misaligned_quartet(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "overlay"
            _create_quartet(repo, ["7.3.7", "7.3.8", "7.3.10"])

            tags_file = tmp_path / "tags.txt"
            tags_file.write_text(
                "111\trefs/tags/matrixos-7.3.8\n"
                "222\trefs/tags/matrixos-7.3.10\n"
                "333\trefs/tags/matrixos-7.3.11\n"
                "444\trefs/tags/matrixos-7.4\n",
                encoding="utf-8",
            )

            out = io.StringIO()
            with redirect_stdout(out):
                rc = check_kernel.main(
                    [
                        "--repo",
                        str(repo),
                        "--tags-file",
                        str(tags_file),
                        "--json",
                        "--fail-on-updates",
                    ]
                )
            self.assertEqual(rc, 2)
            data = json.loads(out.getvalue())
            self.assertEqual(data["status"], "update_available")
            self.assertTrue(data["quartet_aligned"])
            self.assertEqual(data["local_latest"], "7.3.10")
            self.assertEqual(data["upstream_latest"], "7.4")
            self.assertEqual(data["upstream_latest_tag"], "matrixos-7.4")
            self.assertEqual(data["available_updates"], ["7.4", "7.3.11"])

            # Up-to-date check
            tags_same = tmp_path / "tags_same.txt"
            tags_same.write_text("222\trefs/tags/matrixos-7.3.10\n", encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                rc = check_kernel.main(
                    [
                        "--repo",
                        str(repo),
                        "--tags-file",
                        str(tags_same),
                        "--fail-on-updates",
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertIn("Status        : up_to_date", out.getvalue())

            # Misaligned quartet detection
            repo_bad = tmp_path / "overlay_bad"
            _create_quartet(repo_bad, ["7.3.10"], virtual_versions=["7.3.8"])
            report = check_kernel.check_kernel_updates(
                repo_bad, ls_remote_output="222\trefs/tags/matrixos-7.3.10\n"
            )
            self.assertFalse(report.quartet_aligned)
            self.assertIn("MISALIGNED", check_kernel.format_report(report))

    def test_real_git_ls_remote_against_local_git_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            upstream = tmp_path / "matrixos-kernel.git"
            upstream.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=upstream, check=True)
            subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=upstream, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=upstream, check=True)
            (upstream / "README").write_text("kernel\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=upstream, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=upstream, check=True)
            subprocess.run(["git", "tag", "matrixos-7.3.10"], cwd=upstream, check=True)
            subprocess.run(["git", "tag", "-a", "matrixos-7.3.12", "-m", "rel"], cwd=upstream, check=True)

            repo = tmp_path / "overlay"
            _create_quartet(repo, ["7.3.10"])

            report = check_kernel.check_kernel_updates(repo, repo_url=str(upstream))
            self.assertEqual(report.status, "update_available")
            self.assertEqual(report.upstream_latest, "7.3.12")
            self.assertEqual(report.available_updates, ["7.3.12"])

    def test_error_handling_missing_repo_or_tags_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            err = io.StringIO()
            with redirect_stderr(err):
                rc = check_kernel.main(["--repo", str(Path(tmp) / "missing")])
            self.assertEqual(rc, 1)

            err = io.StringIO()
            with redirect_stderr(err):
                rc = check_kernel.main(
                    ["--repo", tmp, "--tags-file", str(Path(tmp) / "no-tags.txt")]
                )
            self.assertEqual(rc, 1)

    def test_linux_firmware_stable_testing_and_live_filtering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "overlay"
            gentoo = tmp_path / "gentoo"
            _create_quartet(repo, ["7.3.10"])
            skel = repo / "sys-kernel/matrixos-initramfs/matrixos-initramfs.skel"
            skel.write_text(
                'BDEPEND="\n\t>=sys-kernel/linux-firmware-20261019\n"\n',
                encoding="utf-8",
            )

            fw_dir = gentoo / "sys-kernel/linux-firmware"
            fw_dir.mkdir(parents=True)
            (fw_dir / "linux-firmware-20261019.ebuild").write_text(
                'EAPI=8\nKEYWORDS="amd64"\n', encoding="utf-8"
            )
            (fw_dir / "linux-firmware-20261115.ebuild").write_text(
                'EAPI=8\nKEYWORDS="~amd64"\n', encoding="utf-8"
            )
            (fw_dir / "linux-firmware-99999999.ebuild").write_text(
                'EAPI=8\nKEYWORDS="~amd64"\n', encoding="utf-8"
            )

            # Testing-only update (ignores 99999999 live ebuild)
            report = check_kernel.check_kernel_updates(
                repo,
                ls_remote_output="222\trefs/tags/matrixos-7.3.10\n",
                gentoo_repo=gentoo,
            )
            fw = report.linux_firmware
            self.assertEqual(fw.pinned_version, "20261019")
            self.assertEqual(fw.gentoo_stable, "20261019")
            self.assertEqual(fw.gentoo_latest, "20261115")
            self.assertEqual(fw.gentoo_latest_keyword, "~amd64")
            self.assertFalse(fw.stable_update_available)
            self.assertTrue(fw.testing_update_available)
            self.assertIn("[~TESTING UPDATE AVAILABLE]", check_kernel.format_report(report))

            # Add a newer stable amd64 release
            (fw_dir / "linux-firmware-20261201.ebuild").write_text(
                'EAPI=8\nKEYWORDS="amd64 arm64"\n', encoding="utf-8"
            )
            report2 = check_kernel.check_kernel_updates(
                repo,
                ls_remote_output="222\trefs/tags/matrixos-7.3.10\n",
                gentoo_repo=gentoo,
            )
            fw2 = report2.linux_firmware
            self.assertEqual(fw2.gentoo_stable, "20261201")
            self.assertEqual(fw2.gentoo_latest, "20261201")
            self.assertEqual(fw2.gentoo_latest_keyword, "amd64")
            self.assertTrue(fw2.stable_update_available)
            self.assertFalse(fw2.testing_update_available)
            self.assertIn("[STABLE UPDATE AVAILABLE]", check_kernel.format_report(report2))


if __name__ == "__main__":
    unittest.main()
