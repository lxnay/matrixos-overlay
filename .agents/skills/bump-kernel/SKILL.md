---
name: bump-kernel
description: >-
  Check https://github.com/lxnay/matrixos-kernel for newer matrixos-<ver>
  upstream tags and check whether sys-kernel/matrixos-initramfs needs a newer
  sys-kernel/linux-firmware floor from Gentoo Portage, then bump the lockstep
  matrixOS kernel quartet (sys-kernel/matrixos-kernel,
  sys-kernel/matrixos-initramfs, sys-kernel/matrixos-kconfig, and
  virtual/dist-kernel) rootlessly via scripts/bump-kernel.sh, regenerating
  Manifests and verifying with pkgcheck. Use when the user asks to check for
  kernel updates or bump the matrixOS kernel version.
---

# Bump the matrixOS Kernel Quartet

Use this workflow to check upstream tags in `https://github.com/lxnay/matrixos-kernel`, check whether `sys-kernel/matrixos-initramfs/matrixos-initramfs.skel` needs a newer `>=sys-kernel/linux-firmware` dependency from Gentoo Portage, and bump all four lockstep kernel packages (`sys-kernel/matrixos-kernel`, `sys-kernel/matrixos-initramfs`, `sys-kernel/matrixos-kconfig`, and `virtual/dist-kernel`) completely rootlessly.

> **Why this is separate from `auto-bump-packages`**: Regular overlay overrides track upstream Gentoo Portage (`::gentoo`), whereas the matrixOS kernel quartet tracks `matrixos-<ver>` git tags on `github.com/lxnay/matrixos-kernel` and is stamped from `*.skel` templates.

## Step 1: Pre-Flight & Check Upstream Kernel Tags + `linux-firmware`

1. **Check git working tree state** so unrelated edits are not mixed into a kernel bump commit:
   ```bash
   git status -s
   ```

2. **Query upstream `matrixos-*` tags and Portage `sys-kernel/linux-firmware`** (rootless via `git ls-remote` + `.cache/gentoo`; requires network access, so run outside a no-network sandbox if needed):
   ```bash
   ./scripts/check-kernel-updates.py --sync-gentoo --max-age 6 --json
   ```
   Useful flags:
   - Omit `--sync-gentoo` if `.cache/gentoo` is already fresh or you want to check against `/var/db/repos/gentoo` offline.
   - `--exclude-prerelease` — skip `_alpha`/`_beta`/`_pre`/`_rc` tags.
   - `--fail-on-updates` — exit code 2 when newer kernel tags exist.

3. **Inspect the JSON report**:
   - Check `quartet_aligned`: if `false`, inspect `quartet_latest` and report the mismatch before bumping.
   - Check `linux_firmware` (`pinned_version`, `gentoo_stable`, `gentoo_latest`, `stable_update_available`, `testing_update_available`) — see Step 2.
   - If `status == "up_to_date"` (or `"ahead"`): report the current `local_latest`, `upstream_latest_tag`, and `linux_firmware` status, and stop — no kernel bump needed.
   - If `status == "update_available"`:
     - Default target is `upstream_latest` (unless the user asked for a specific version in `available_updates`).
     - **Major/minor series jump check**: if the major or minor version changes (e.g., `7.3.10` -> `7.4`), inspect `sys-kernel/matrixos-{kernel,initramfs,kconfig}/*.skel` and ask the user whether any `.skel` updates (new dracut/kconfig options, `KV` formatting, or `linux-firmware` floor) are needed before bumping. For patch releases in the same series (e.g., `7.3.10` -> `7.3.11`), proceed directly with the existing `*.skel` templates (after Step 2's `linux-firmware` check).

## Step 2: Evaluate `sys-kernel/linux-firmware` Floor in `matrixos-initramfs.skel`

`sys-kernel/matrixos-initramfs/matrixos-initramfs.skel` pins `>=sys-kernel/linux-firmware-<YYYYMMDD>` in `BDEPEND` so Portage upgrades `linux-firmware` before `dracut` builds the initramfs.

Evaluate `report.linux_firmware`:
1. **Newer stable `amd64` available (`stable_update_available == true`)**:
   - Recommend bumping `>=sys-kernel/linux-firmware-<old>` in `sys-kernel/matrixos-initramfs/matrixos-initramfs.skel` to `>=sys-kernel/linux-firmware-<gentoo_stable>` **before** running `bump-kernel.sh` (safe for both matrixOS seeders and external overlay users).
2. **Only a newer `~amd64` testing version available (`testing_update_available == true`)**:
   - Note that `../matrixos/build/seeders/common/portage/package.accept_keywords/linux-firmware` accepts `~amd64`, whereas external overlay users may not.
   - **Ask the user** before pinning a `~amd64`-only `linux-firmware` version (especially on major/minor kernel jumps).
   - **Optional exact verification (`MODULE_FIRMWARE`)**: When deciding whether a new kernel series strictly requires a newer `linux-firmware` blob, compare newly added `MODULE_FIRMWARE("...")` declarations between the previous and new kernel tarballs (in `.cache/distfiles/matrixos-<ver>.tar.gz` or via upstream git diff) against `/lib/firmware` (or the pinned `linux-firmware` `WHENCE` index) to check if any newly required firmware path is missing.
3. **Already up to date**: leave `matrixos-initramfs.skel` untouched.

*(Editing `matrixos-initramfs.skel` only affects the new bumped version and future bumps; do not retroactively edit already-released older ebuilds.)*

## Step 3: Run the Rootless Kernel Bump

Execute `scripts/bump-kernel.sh` from the repository root with the target Portage version (without the `matrixos-` prefix):

```bash
./scripts/bump-kernel.sh <new_ver>
```

What this does:
- Validates `<new_ver>` via `portage.versions.ververify`, verifies all four `*.skel` templates exist, and refuses to overwrite an existing `<pkg>-<new_ver>.ebuild` unless `--force` is passed.
- Copies each `*.skel` to `<pkg>-<new_ver>.ebuild` and invokes `./scripts/portage-run.py -- ebuild <ebuild> manifest` (downloading `matrixos-<new_ver>.tar.gz` into `.cache/distfiles/` rootlessly). Changes stay unstaged in the working tree by default (pass `--stage` only if you want `git add`).
- If you updated `matrixos-initramfs.skel` in Step 2, `bump-kernel.sh` automatically copies the updated template and refreshes its `MISC` hash in `sys-kernel/matrixos-initramfs/Manifest`.
- **Sandbox note**: Fetching an uncached upstream tarball over HTTPS requires network access (no root or `.git/` writes needed).

## Step 4: Verify Quartet Lockstep, Manifests & `pkgcheck`

1. **Verify all four new ebuilds and `Manifest` entries**:
   ```bash
   ls -1 sys-kernel/matrixos-{kernel,initramfs,kconfig}/*-<new_ver>.ebuild virtual/dist-kernel/*-<new_ver>.ebuild
   grep -E "matrixos-<new_ver>\.tar\.gz|<new_ver>\.ebuild" sys-kernel/matrixos-kernel/Manifest
   git status -s
   ```
   Confirm:
   - All four packages have `<pn>-<new_ver>.ebuild` created in the working tree.
   - `sys-kernel/matrixos-kernel/Manifest` contains the `DIST matrixos-<new_ver>.tar.gz` entry and `EBUILD` hash.
   - `*.skel` templates were only modified if intentionally updated (e.g., `linux-firmware` floor in Step 2).

2. **Run rootless `pkgcheck` QA scan**:
   ```bash
   ./scripts/portage-run.py -- pkgcheck scan --repo matrixos \
     sys-kernel/matrixos-kernel sys-kernel/matrixos-initramfs \
     sys-kernel/matrixos-kconfig virtual/dist-kernel
   ```
   Triage results carefully:
   - **Must be zero**: `Manifest` mismatches/missing distfiles, missing `${FILESDIR}`, or broken inter-quartet dependencies.
   - **Expected / pre-existing (do not churn during a routine bump)**: `.skel`-originating style/info notices (`RedundantVersion`, `EmptyGlobalAssignment`, `RedundantDodir`, `UnusedLocalUse`, `MissingPackageRevision`, `NonsolvableDepsIn*` on non-systemd profiles).

## Step 5: Optional Pruning of Old Kernel Versions

- After bumping, check if more than 3 kernel versions now exist:
  ```bash
  ./scripts/clean-kernel.sh --dry-run
  ```
- If the user wants old kernel versions pruned too, commit the bump first (keeping commits focused), then run the `clean-old-kernels` skill as a separate commit.

## Step 6: Commit, Push & Report

Once Step 4 verification passes (zero `Manifest` / `${FILESDIR}` / quartet dependency regressions):

1. **Stage only the touched kernel quartet directories** (verifying `git status -s` contains no unrelated edits):
   ```bash
   git add -A sys-kernel/matrixos-kernel sys-kernel/matrixos-initramfs sys-kernel/matrixos-kconfig virtual/dist-kernel
   ```
2. **Commit** (unless the user explicitly asked not to commit):
   ```bash
   git commit -m "sys-kernel/matrixos-kernel: version bump to <new_ver>"
   ```
3. **Push** to the remote (unless the user explicitly asked not to push):
   ```bash
   git push
   ```
   *(If you also run `clean-old-kernels` in Step 5, make it a separate follow-up commit and push.)*
4. **Summarize**: `old_ver -> new_ver` (upstream tag `matrixos-<new_ver>`), `linux-firmware` pin decision, quartet lockstep + `Manifest` verification, `pkgcheck` outcome, and the pushed commit hash.
