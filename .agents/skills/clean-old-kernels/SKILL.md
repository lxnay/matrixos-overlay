---
name: clean-old-kernels
description: >-
  Clean up old matrixOS kernel ebuilds across sys-kernel/matrixos-kernel,
  sys-kernel/matrixos-initramfs, sys-kernel/matrixos-kconfig, and
  virtual/dist-kernel using Portage version ranking, keeping the latest N
  versions (default 3), pruning orphaned files/, and regenerating Manifests.
  Use when the user asks to clean up, prune, or remove old kernel versions or
  kernel ebuilds in matrixos-overlay.
---

# Clean Up Old Kernel Ebuilds

Use this workflow to prune obsolete kernel ebuilds across the lockstep kernel quartet (`sys-kernel/matrixos-kernel`, `sys-kernel/matrixos-initramfs`, `sys-kernel/matrixos-kconfig`, and `virtual/dist-kernel`) while preserving the latest versions (default `3`), keeping `*.skel` templates intact, and regenerating every modified `Manifest` rootlessly.

## Step 1: Pre-Flight Checks & Dry-Run Preview

1. **Check git working tree state** so unrelated edits are never mixed into a kernel cleanup commit:
   ```bash
   git status -s
   ```
   If unrelated changes are already staged or dirty, warn the user before staging/committing kernel removals.

2. **Preview with `--dry-run`** from the repository root (pass `--keep N` if the user requested a count other than `3`, or explicit exact `PVR` version(s) like `7.0.9` if removing specific versions):
   ```bash
   ./scripts/clean-kernel.sh --dry-run
   ```

3. **Verify quartet alignment & seeder pins**:
   - Confirm the **Keep** versions are the latest `N` Portage-ranked base versions (`PV`) and match across all four packages (`matrixos-kernel`, `matrixos-initramfs`, `matrixos-kconfig`, `virtual/dist-kernel`).
   - Check `../matrixos/build/seeders/*/portage/` (if a local checkout is present) for any version-pinned kernel atoms (`=sys-kernel/matrixos-*` or `=virtual/dist-kernel-*`):
     ```bash
     grep -rn "matrixos-kernel\|matrixos-initramfs\|matrixos-kconfig\|dist-kernel" ../matrixos/build/seeders/*/portage/ 2>/dev/null || true
     ```
     If a pinned version is slated for removal, stop and ask the user before proceeding.

## Step 2: Verify Orphan `files/` Entries

If `--dry-run` reports **Orphan** entries under `files/`:
1. Cross-check that none of those names are referenced by any kept `.ebuild`, `*.skel`, or other package in the overlay:
   ```bash
   grep -rn "<orphan-name>" sys-kernel/ virtual/
   ```
2. If every reference belongs solely to ebuilds being removed, pass `--prune-files`. If any file's purpose is ambiguous, ask the user before pruning it.

## Step 3: Execute Rootless Cleanup

Run the cleanup script:

```bash
# Standard cleanup (keeps latest 3 versions and regenerates Manifests rootlessly):
./scripts/clean-kernel.sh

# With verified orphan files/ pruning:
./scripts/clean-kernel.sh --prune-files

# Custom retention count:
./scripts/clean-kernel.sh --keep <N> --prune-files
```

Execution notes:
- **No root or `.git/` writes required**: `clean-kernel.py` edits working-tree files directly, automatically builds a rootless Portage environment under `.cache/` (`DISTDIR`, `PORTAGE_TMPDIR`, `PORTAGE_CONFIGROOT`), and runs `ebuild <latest-remaining-ebuild> manifest` once per modified package. Existing `DIST` hashes for kept ebuilds are preserved offline without re-downloading. Pass `--stage` only if you explicitly want `git rm` / `git add` auto-staging.
- **Manifest failure**: If `ebuild ... manifest` fails because a distfile for a kept ebuild is missing from `Manifest` and needs network access, report it clearly or run with network access.

## Step 4: Verify Quartet Lockstep, Manifests & `pkgcheck`

Run all verification checks after cleanup:

1. **Verify kept ebuilds, untouched `*.skel` templates, and regenerated `Manifest`s**:
   ```bash
   ls -1 sys-kernel/matrixos-{kernel,initramfs,kconfig}/*.{ebuild,skel} virtual/dist-kernel/*.{ebuild,skel}
   git diff --shortstat
   ```
   Confirm:
   - All four packages keep the exact same base `PV` set.
   - All four `*.skel` files are untouched.
   - Each `Manifest` lists only the kept ebuilds, kept `files/` (`AUX`), `MISC`, and `DIST` entries.

2. **Run rootless `pkgcheck` QA scan**:
   ```bash
   ./scripts/portage-run.py -- pkgcheck scan --repo matrixos \
     sys-kernel/matrixos-kernel sys-kernel/matrixos-initramfs \
     sys-kernel/matrixos-kconfig virtual/dist-kernel
   ```
   Note: the first scan warms `.cache/xdg-cache/` (~20–30s); subsequent scans are fast.
   **Triage results carefully**:
   - **Must be zero**: `Manifest` errors/mismatches, `UnusedFiles`, missing `${FILESDIR}` files, or broken `matrixos-*`/`dist-kernel` inter-package deps.
   - **Expected / pre-existing (do not churn during cleanup)**: `.skel`-originating style/info notices (`RedundantVersion` on keeping 3 `virtual/dist-kernel` versions, `EmptyGlobalAssignment`, `RedundantDodir`, `UnusedLocalUse`, `MissingPackageRevision`, `NonsolvableDepsIn*` on non-systemd profiles).

3. **Run script tests** (if any file under `scripts/` was modified):
   ```bash
   ./scripts/test.sh
   ```

## Step 5: Commit, Push & Report

Once Step 4 verification passes (zero `Manifest` / `UnusedFiles` / quartet dependency regressions):

1. **Stage only the touched kernel quartet directories** (verifying `git status -s` contains no unrelated edits):
   ```bash
   git add -A sys-kernel/matrixos-kernel sys-kernel/matrixos-initramfs sys-kernel/matrixos-kconfig virtual/dist-kernel
   ```
2. **Commit** (skip if 0 files changed, or if the user explicitly requested `--dry-run` / no-commit):
   ```bash
   git commit -m "sys-kernel: prune old kernel ebuilds, keep latest <N>"
   ```
3. **Push** to the remote (unless the user explicitly asked not to push):
   ```bash
   git push
   ```
4. **Summarize**: kept versions, count of removed ebuilds and pruned `files/` entries, `pkgcheck` outcome (distinguishing zero cleanup regressions from pre-existing `.skel` notices), and the pushed commit hash.
