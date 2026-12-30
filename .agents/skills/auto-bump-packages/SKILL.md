---
name: auto-bump-packages
description: >-
  Check matrixos-overlay packages against upstream Gentoo Portage and auto-bump
  outdated ebuilds while preserving required matrixOS/OSTree patches, branding,
  and SecureBoot integration, keeping the bumped version plus at least 2 older
  versions (latest 3 per SLOT) and pruning older ebuilds/stale files/, showing
  clear old-to-new and upstream-to-overlay diffs, dropping obsolete upstream
  workarounds, and asking the user whenever intent or patch compatibility is
  uncertain. Use when the user asks to check for Gentoo upstream updates, bump
  overlay packages, or sync overridden ebuilds with ::gentoo.
---

# Auto-Bump Overlay Packages from Upstream Gentoo

Use this workflow to detect overlay packages that have newer versions in official Gentoo Portage and bump them cleanly — **completely rootless**, without `sudo`, `emerge-webrsync`, or touching `/var/db/repos/gentoo` or `/etc/portage` — while preserving only the local changes that matrixOS and OSTree actually need.

## Step 1: Pre-Flight, Sync Local Portage Snapshot & Discover Outdated Packages

First check `git status -s` so unrelated edits are not accidentally mixed into package bump commits.

Run the upstream update checker with `--sync` from the repository root (this pulls the latest upstream Gentoo Portage snapshot rootlessly into the `.gitignore`-d `.cache/gentoo/` directory, skipping re-sync if already refreshed within the last 6 hours):

```bash
./scripts/check-upstream-updates.py --sync --max-age 6 --json
```

Useful flags:
- `--sync` / `--sync-method auto|rsync|git|tarball` — refresh `.cache/gentoo/` rootlessly (requires network access; run outside sandbox if needed). Omit `--sync` when working offline against an already-synced `.cache/gentoo/` (or `/var/db/repos/gentoo` fallback).
- `--stable-only` — restrict to stable `amd64` upstream versions (skipping `~amd64`).
- `<cat>/<pkg> ...` — limit the check to specific package(s) requested by the user.
- `--all` — also inspect `up_to_date` and `ahead` packages (useful for auditing whether temporary overrides can now be dropped).

Notes:
- `virtual/dist-kernel` is intentionally excluded; kernel bumps are handled in lockstep via `./scripts/bump-kernel.sh`.
- Always use the `gentoo_repo`, `gentoo_ebuild`, and `gentoo_base_ebuild` paths emitted by the JSON output (which point into `.cache/gentoo/`), rather than hardcoding `/var/db/repos/gentoo`.
- **Always cross-check `matrixos.git` `build/seeders/` BEFORE recommending or applying bumps**:
  - Inspect **whichever is newer** between the local checkout (`../matrixos/build/seeders/`, checking `HEAD` as well as latest `origin/main` and `devel` branches) and `https://github.com/lxnay/matrixos.git`.
  - Check **effective keywords** (`make.conf` `ACCEPT_KEYWORDS` — default stable `amd64` — plus `build/seeders/*/portage/package.accept_keywords/*`, including symlinks to `common/`). Only treat `~amd64` upstream versions as actionable if `matrixos.git` explicitly accepts `~amd64` for that package/version (e.g. `=media-libs/mesa-26* ~amd64`). For every package kept on stable `amd64` in `matrixos.git` (e.g. `gnome-base/gdm`, `gnome-base/gnome-control-center`, `sys-boot/grub`, `sys-boot/plymouth`, `media-video/pipewire`), **do not** recommend bumping to `~amd64` or `_rc` versions unless the user explicitly asks.
  - Check **effective USE flags** across all seeder flavors (`common`, `00-bedrock`, `10-server`, `20-gnome`, `21-cosmic`, `22-kde`, etc.): `make.conf` (`USE`, `VIDEO_CARDS`, `GRUB_PLATFORMS`, `PYTHON_TARGETS`) and `build/seeders/*/portage/package.use/*`. Verify that any new/removed/renamed `IUSE` or `REQUIRED_USE` in the upstream ebuild is compatible with what `matrixos.git` configures (and flag any `package.use` adjustments needed).
  - Check **masks & repo pins**: `build/seeders/*/portage/package.mask/*` and `build/seeders/*/packages.conf` (`::matrixos` pins).
- If the user did not specify which packages to bump, present the summary separating **actionable updates** (matching `matrixos.git`'s active keyword track) from **skipped `~amd64` / pre-release updates**, and confirm scope before modifying multiple risky/major-version packages at once.

## Step 2: Extract the Exact Local Delta & Gather matrixOS Context

For each target package `<cat>/<pkg>`:

1. **Inspect git history** to understand why the override exists and how prior bumps were handled:
   ```bash
   git log -n 10 --oneline -- <cat>/<pkg>
   git show --stat <recent-commit>
   ```
2. **Compute a 3-way baseline diff** using the paths reported by `check-upstream-updates.py --json`:
   - If `gentoo_base_ebuild` is non-null:
     ```bash
     diff -u <gentoo_base_ebuild> <overlay_ebuild>
     ```
     This isolates the exact matrixOS delta from upstream Gentoo.
   - If `gentoo_base_ebuild` is null (upstream removed the old version): diff `<gentoo_ebuild>` against `<overlay_ebuild>` AND inspect `git log -p -- <cat>/<pkg>` to separate matrixOS edits from upstream Gentoo churn.
3. **Inspect `files/` deltas**:
   - Check `overlay_only_files`, `gentoo_only_files`, and `diff -u` on any `shared_files` that differ between the overlay and `<gentoo_repo>/<cat>/<pkg>/files/`.
4. **Consult matrixOS documentation and seeder configuration**:
   - Read [references/matrixos-overrides.md](./references/matrixos-overrides.md) for the known classification of overrides in this overlay.
   - Always check **whichever is newer** between the local checkout (`../matrixos/build/`, checking `HEAD`, `origin/main`, and `devel` refs) and `https://github.com/lxnay/matrixos.git` across **all** seeder flavors (`common`, `00-bedrock`, `10-server`, `20-gnome`, `21-cosmic`, `22-kde`, etc.):
     - `build/seeders/*/portage/make.conf` (`ACCEPT_KEYWORDS`, global `USE`, `VIDEO_CARDS`, `GRUB_PLATFORMS`, `PYTHON_TARGETS`)
     - `build/seeders/*/portage/package.accept_keywords/*` (whether `~amd64` is explicitly accepted for this exact package/version — if NOT, treat the package as **stable `amd64` only** and do not bump to `~amd64` or `_rc` versions unless the user explicitly asks)
     - `build/seeders/*/portage/package.use/*` (every USE flag matrixOS enables or disables for this package — verify against the new upstream ebuild's `IUSE`, `REQUIRED_USE`, and `DEPEND`/`RDEPEND` so removed, renamed, or newly added flags do not break seeder builds)
     - `build/seeders/*/portage/package.mask/*` (packages explicitly masked from `::gentoo` MUST stay in this overlay)
     - `build/seeders/*/packages.conf` (packages pinned to `::matrixos` vs unpinned)
     - `release/` and `image/` hooks (OSTree layout, bootloader, SecureBoot assumptions)

## Step 3: Classify Every Local Change (Keep vs Drop vs Ask)

Evaluate every hunk in the local diff and every file in `files/`:

### KEEP (Required for matrixOS / OSTree)
- **OSTree filesystem & immutability fixes**:
  - Zero-mtime cache workarounds (e.g. `media-libs/mesa` on-disk shader cache patch).
  - `/etc` vs `/usr/etc` symlink fixes (e.g. `media-video/pipewire` using absolute `/usr/share/alsa/...` symlinks instead of `../../../usr/share/...`).
  - OSTree core, bootloader, dracut, and container runtime patches (`dev-util/ostree`, `app-containers/snapd`).
- **SecureBoot & Bootloader chain**:
  - `sys-boot/grub` `+sbat4` USE flag, `sbat.csv` / `sbat.csv.in`, and theme configuration.
  - `sys-boot/shim` `DEPEND` on `grub[sbat4]`.
  - `app-crypt/sbctl` custom `91-sbctl.install` and `sys-apps/pcsc-lite` `RDEPEND`.
- **matrixOS branding, artwork & desktop defaults**:
  - `matrixos-artwork-{gnome,grub,plymouth}` dependencies, logo patches/paths, `plymouthd.conf`, and dconf defaults (`gdm`, `gnome-control-center`, `gnome-shell-extension-dash-to-panel`, `grub`, `plymouth`), along with removing upstream Gentoo logo tarballs/icons.
- **matrixOS kernel integration**:
  - `sys-kernel/matrixos-kernel` entry in `virtual/linux-sources`.

### DROP (No Longer Needed)
- **Fixed upstream Gentoo workarounds**: e.g. moving `vala_setup` from `pkg_setup()` to `src_prepare()` (`dev-libs/libjcat`, `x11-misc/colord`, `sys-libs/snapd-glib`) or adding a missing `BDEPEND` (`media-video/celluloid`) **only once verified fixed in `<gentoo_ebuild>`**.
- **Stale upstream Gentoo patches in `files/`**: patches copied from older Gentoo versions that are no longer referenced by any remaining ebuild in `<cat>/<pkg>/`.
- **Obsolete whole-package overrides**: if every local change was a temporary Gentoo bug workaround that is now resolved in `<gentoo_ebuild>`, AND the package is not masked in `../matrixos/build/seeders/*/portage/package.mask/`, **propose removing the package from the overlay** instead of bumping it.

### ASK THE USER (Do Not Guess)
Stop and ask the user interactively whenever:
1. **Ambiguous patch necessity**: It is unclear whether a local patch/tweak is still required by OSTree or matrixOS, or whether upstream already subsumed it.
2. **Major-version or conflicting rebase**: A local patch or `sbat.csv` / config file targets code that changed significantly in the new upstream version (e.g. `sys-boot/grub` 2.14 -> 2.16, `sys-boot/plymouth` 22 -> 24, `sys-boot/shim` 16.1 -> 16.1_p8).
3. **Keywording change**: Upstream's new version is `~amd64` (or `_rc`/`_beta`/`_alpha`) while `matrixos.git` (`build/seeders/*/portage/make.conf` and `package.accept_keywords/*`) keeps that package on stable `amd64`. Do **not** auto-bump or stabilize such packages; skip them by default and only bump if `matrixos.git` accepts `~amd64` for that version or the user explicitly asks.
4. **USE flag / `REQUIRED_USE` change affecting seeders**: The new upstream ebuild removes, renames, or adds a USE flag or `REQUIRED_USE` constraint that conflicts with `matrixos.git`'s `build/seeders/*/portage/package.use/*` or `make.conf` (e.g. dropped `gtk`/`kde` flags or new `X` flag requirements).
5. **Dropping an override completely**: Before deleting a whole package directory from the overlay because upstream fixed the workaround.
6. **Pinned or multi-slot older versions**: Before removing an older ebuild in `<cat>/<pkg>/` if it is explicitly pinned in `../matrixos/build/seeders/*/portage/` or serves a distinct `SLOT` still needed by matrixOS.

## Step 4: Apply the Bump Cleanly

1. **Start from upstream**: Copy `<gentoo_ebuild>` to `<cat>/<pkg>/<pn>-<new_ver>.ebuild` rather than patching the old overlay ebuild forward — this ensures all upstream Gentoo fixes, EAPI/eclass updates, and dependency updates are inherited cleanly.
2. **Sync upstream `files/` and `metadata.xml`**:
   - Copy any files referenced by `<gentoo_ebuild>` from `<gentoo_repo>/<cat>/<pkg>/files/` into `<cat>/<pkg>/files/` (do NOT overwrite matrixOS-owned files).
   - Sync `metadata.xml` from upstream if new USE flags were added (preserving any matrixOS custom USE flag descriptions like `sbat4`).
3. **Re-apply KEEP hunks**:
   - Apply only the required matrixOS/OSTree/branding edits to the new ebuild.
   - Annotate each non-obvious local change with `# matrixOS: <short reason>`.
   - If the overlay previously carried a local `-rN` revision above an identical upstream version, reset to the new upstream `PVR` unless the overlay needs to outrank an identical upstream `PVR`.
4. **Prune only ebuilds older than the latest 3 (never delete the previous version)**:
   - **Never delete the previous version.** Always keep the newly bumped ebuild plus at least **2 older versions** in the same `SLOT` (i.e. keep the latest **3** Portage-ranked versions in that `SLOT`, plus any older version explicitly pinned in `../matrixos/build/seeders/*/portage/` or serving a separate `SLOT`).
   - Only remove ebuilds older than the latest 3 from the working tree (`rm <cat>/<pkg>/<pn>-<old_ver>.ebuild`), leaving `.git/` untouched until the final commit step.
   - If the new upstream version is `~amd64` and not accepted by `../matrixos/build/seeders/*/portage/package.accept_keywords/`, ask the user whether to stabilize `amd64` on the new version (remembering the previous stable ebuild remains kept alongside it).
5. **Verify `${FILESDIR}` references & prune stale `files/`**:
   - After pruning ebuilds older than the latest 3, confirm every `${FILESDIR}/...` path referenced by **any** remaining `.ebuild` in `<cat>/<pkg>/` exists in `files/`.
   - Only remove stale upstream patches/files under `files/` that are no longer referenced by **any** remaining `.ebuild` (`rm`), confirming with the user first if an unreferenced file looks matrixOS-specific.

## Step 5: Regenerate Manifest & Verify (Rootless)

Run these checks for every bumped package via `./scripts/portage-run.py` (uses `.cache/{gentoo,distfiles,tmp,portage-config,pkgcore-config}` with no root credentials needed):

1. **Regenerate Manifest** (downloads any missing distfiles into `.cache/distfiles/`; if network access is blocked by the sandbox, re-run outside sandbox with user permission or report clearly):
   ```bash
   ./scripts/portage-run.py -- ebuild <cat>/<pkg>/<pn>-<new_ver>.ebuild manifest
   ```
2. **Audit BOTH diffs** (and include them in your summary so the user can inspect changes at a glance):
   - **Old overlay version -> New bumped version** (shows everything that changed between the previous ebuild and the new one):
     ```bash
     diff -u <prev_overlay_ebuild> <cat>/<pkg>/<pn>-<new_ver>.ebuild
     ```
   - **Upstream Gentoo -> New overlay version** (verifies the final delta contains **only** intentional matrixOS changes and no accidental regressions of upstream Gentoo fixes):
     ```bash
     diff -u <gentoo_ebuild> <cat>/<pkg>/<pn>-<new_ver>.ebuild
     ```
3. **Run QA scan rootlessly** (against the freshly synced `.cache/gentoo` master repo; first run warms `.cache/xdg-cache/`):
   ```bash
   ./scripts/portage-run.py -- pkgcheck scan --repo matrixos <cat>/<pkg>
   ```
   Fix any errors or warnings introduced by the bump (`Manifest` mismatches, `UnusedFiles`, missing `${FILESDIR}`, broken deps/EAPI/eclass issues) without churning unrelated upstream Gentoo style notices.
4. **Optional patch-apply sanity check (`prepare`)** (recommended when a bumped package carries local `eapply`/`PATCHES` patches):
   ```bash
   ./scripts/portage-run.py -- ebuild <cat>/<pkg>/<pn>-<new_ver>.ebuild clean prepare clean
   ```
   Unpacks sources and applies all patches inside `.cache/tmp/` completely rootless to prove patches still apply cleanly against the new upstream release!
   Note: `--sync` and fetching uncached distfiles during `manifest` require network access (still zero root credentials or `.git/` writes needed until committing).
5. **Commit, push & summarize (with diffs)**:
   - Once `Manifest`, both diff audits, and `pkgcheck` pass for a package (and unless the user explicitly asked not to commit/push):
     - Stage that package directory (`git add -A <cat>/<pkg>`), commit one focused commit per package (`<cat>/<pkg>: version bump to <new_ver>`, or `<cat>/<pkg>: drop obsolete override` if removed), and run `git push` after all bumped packages are committed.
   - **Always show clear diffs in your report** for each bumped package:
     - The unified diff between the previous overlay version and the new bumped version (`diff -u <prev_overlay_ebuild> <new_overlay_ebuild>` — concise or hunk-by-hunk if large, never omitted!).
     - The unified diff between upstream Gentoo and the new overlay version (`diff -u <gentoo_ebuild> <new_overlay_ebuild>` — showing exact matrixOS customizations preserved).
   - Also list: `matrixos.git` keyword & USE-flag compatibility check, kept versions (latest 3), pruned older versions/stale `files/`, `pkgcheck` / `Manifest` verification results, pushed commit hash(es), and any packages skipped pending user decision or stable keywording.
