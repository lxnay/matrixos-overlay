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

Use this workflow to prune obsolete kernel ebuilds across the lockstep kernel quartet (`sys-kernel/matrixos-kernel`, `sys-kernel/matrixos-initramfs`, `sys-kernel/matrixos-kconfig`, and `virtual/dist-kernel`) while preserving the latest versions (default `3`), keeping `*.skel` templates intact, and regenerating every modified `Manifest`.

## Step 1: Preview with `--dry-run`

Always start with a dry run from the repository root (pass `--keep N` if the user requested a number other than `3`, or pass explicit version(s) like `7.0.9` if the user asked to remove specific version(s)):

```bash
./scripts/clean-kernel.sh --dry-run
```

Inspect the preview output carefully:
1. Verify the **Keep** versions are the latest `N` Portage-ranked base versions (`PV`) and match across all four packages (`matrixos-kernel`, `matrixos-initramfs`, `matrixos-kconfig`, and `virtual/dist-kernel`).
2. Check whether any version slated for removal is pinned in `../matrixos/build/seeders/*/portage/` (if a local `../matrixos` checkout is present). If a pinned version would be removed, stop and ask the user before proceeding.
3. Check any reported **Orphan** entries under `files/` (e.g., version-specific hotfix directories or retired kconfig fragments).

## Step 2: Confirm Orphan `files/` Handling

If `--dry-run` reports orphaned `files/` entries:
- Double-check that none of those entries are referenced by any kept `.ebuild` or `*.skel` file (or by another package in the overlay).
- If they are clearly obsolete (only referenced by ebuilds being removed), include `--prune-files` — or ask the user if any file's purpose is unclear.

## Step 3: Execute the Cleanup

Run the cleanup script:

```bash
# Standard cleanup (keeps latest 3 versions and regenerates Manifests):
./scripts/clean-kernel.sh

# With orphaned files/ pruning:
./scripts/clean-kernel.sh --prune-files

# Custom retention count:
./scripts/clean-kernel.sh --keep <N> --prune-files
```

Notes:
- The script runs completely rootless: it uses `git rm` for tracked files, configures a local rootless Portage environment under `.cache/`, runs `ebuild <latest-remaining-ebuild> manifest` once per modified package, and stages the updated `Manifest` with `git add`.
- If `ebuild ... manifest` fails because a distfile for a kept ebuild is missing locally and requires network access, report the limitation clearly or re-run outside the sandbox with user permission.

## Step 4: Verify Quartet Lockstep & QA

After cleanup completes, run all verification checks:

1. **Verify lockstep & untouched skeletons**:
   ```bash
   ls sys-kernel/matrixos-kernel/*.ebuild sys-kernel/matrixos-initramfs/*.ebuild sys-kernel/matrixos-kconfig/*.ebuild virtual/dist-kernel/*.ebuild
   git status -s
   ```
   Confirm:
   - All four packages have the exact same kept base versions (`PV`).
   - All four `*.skel` templates are untouched.
   - No dangling `${FILESDIR}` references remain in kept ebuilds.
2. **Run `pkgcheck` QA scan (rootless)**:
   ```bash
   ./scripts/portage-run.py -- pkgcheck scan --repo matrixos sys-kernel/matrixos-kernel sys-kernel/matrixos-initramfs sys-kernel/matrixos-kconfig virtual/dist-kernel
   ```
3. **Run script test suite** (if any script was touched):
   ```bash
   ./scripts/test.sh
   ```

## Step 5: Report & Optional Commit

- Summarize which versions were kept, how many ebuilds (and `files/` entries, if pruned) were removed, and the `pkgcheck` result.
- Only create a git commit if the user asked to commit (e.g., `sys-kernel: prune old kernel ebuilds, keep latest 3`). Never run `git push` unless explicitly instructed.
