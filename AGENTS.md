# Agent Guidelines for matrixos-overlay

This document defines the conventions, guardrails, and verification standards that AI coding agents must follow when working in this Gentoo Portage overlay. See also [README.md](README.md) and the main matrixOS repository ([github.com/lxnay/matrixos](https://github.com/lxnay/matrixos), typically checked out alongside this repo at `../matrixos`).

## 1. Repository Layout & Boundaries

`matrixos-overlay` is the official Gentoo Portage overlay (`profiles/repo_name` = `matrixos`, `metadata/layout.conf` = `masters = gentoo`) for **matrixOS**, a Gentoo-based Linux distribution using **OSTree** for atomic, immutable upgrades.

Packages in this overlay fall into three categories:

- **Kernel quartet (lockstep)** — `sys-kernel/matrixos-kernel`, `sys-kernel/matrixos-initramfs`, `sys-kernel/matrixos-kconfig`, and `virtual/dist-kernel`. Versioned together from `*.skel` templates via `scripts/check-kernel-updates.py` / `scripts/bump-kernel.sh` and pruned via `scripts/clean-kernel.sh` (`scripts/clean-kernel.py`).
- **matrixOS-native packages** — Packages unique to matrixOS (not in `::gentoo`), e.g. `acct-group/sudoers-config`, `acct-user/matrixos-*`, `app-admin/flatpak-remotes`, `app-admin/vector`, `gnome-base/dconf-setup`, `sys-apps/coolercontrold`, `sys-boot/matrixos-artwork-*`, `sys-power/asusctl`, `virtual/matrixos-*`, `x11-themes/matrixos-artwork-gnome`.
- **Upstream Gentoo overrides** — Packages that also exist in `::gentoo` (synced rootlessly into `.cache/gentoo/` via `scripts/sync-gentoo.py`, falling back to `/var/db/repos/gentoo`) and are overridden here for OSTree compatibility, matrixOS branding/defaults, SecureBoot/SBAT integration, kernel integration, or temporary upstream bug workarounds.

Other top-level directories:

- `scripts/` — Overlay maintenance scripts (`bump-kernel.sh`, `check-kernel-updates.py`, `clean-kernel.sh`, `clean-kernel.py`, `check-upstream-updates.py`, `sync-gentoo.py`, `portage_env.py`, `portage-run.py`, `test.sh`) and their tests (`scripts/tests/`).
- `.agents/skills/` — Workspace agent skills (`auto-bump-packages`, `bump-kernel`, `clean-old-kernels`).
- `.cache/` — Gitignored rootless workspace (`gentoo/`, `distfiles/`, `tmp/`, `portage-config/`, `pkgcore-config/`, `xdg-cache/`, `vdb/`) used so syncing Portage, running `ebuild ... manifest`/`prepare`, and running `pkgcheck` never require root credentials.
- `metadata/`, `profiles/` — Portage repository metadata (`layout.conf`, `repo_name`).

**Boundaries:**
- Never read, copy, or commit secrets/signing keys from the host or `../matrixos/private/`.
- Never modify `/var/db/repos/gentoo`, `/var/cache/distfiles`, or `/etc/portage`; use the rootless `.cache/` workspace (`scripts/sync-gentoo.py`, `scripts/portage-run.py`) instead of requiring root or `emerge-webrsync`.

## 2. Gentoo & Portage Overlay Guardrails

- **Manifests are required (rootless)**: `metadata/layout.conf` uses full (thick) manifests (`EBUILD`, `AUX`, `MISC`, `DIST`). Every change that adds, edits, or removes an `.ebuild` or a file under `files/` **must** update that package's `Manifest` via `./scripts/portage-run.py -- ebuild <path-to-ebuild> manifest` (runs rootless using `.cache/distfiles/` and `.cache/gentoo/`).
- **Portage version comparison**: Always use `portage.versions` (`vercmp`, `pkgsplit`, `catpkgsplit`) to rank or compare ebuild versions — never naive string or SemVer sorting (e.g. `7.3.10 > 7.3.8`, `7.3.1 > 7.3`, `_pN`/`_rcN`/`-rN` suffixes).
- **Annotate local changes**: When overriding an upstream Gentoo ebuild, mark matrixOS-specific edits with `# matrixOS: <reason>` comments so future version bumps can immediately distinguish intentional changes from upstream drift.
- **Keep the overlay minimal**: If an override only existed as a temporary workaround for an upstream Gentoo bug (e.g. `vala_setup` called in `pkg_setup` instead of `src_prepare`, missing `BDEPEND`, or a version ahead of Gentoo) and upstream has fixed or caught up with it, prefer removing the package from the overlay (confirming with the user if unsure and checking `../matrixos/build/seeders/*/portage/package.mask/`).
- **Kernel quartet lockstep**: `virtual/dist-kernel` is owned by the matrixOS kernel pipeline — **never** bump it from upstream `::gentoo`. Always keep `sys-kernel/matrixos-{kernel,initramfs,kconfig}` and `virtual/dist-kernel` aligned.
- **`files/` & old-ebuild hygiene**: When bumping an overridden package to a new upstream version, **never delete the previous version** — keep the newly bumped version plus at least **2 older versions** (latest **3** versions in the same `SLOT`, plus any version pinned in `../matrixos/build/seeders/*/portage/`), pruning only versions older than the latest 3. Sync any new upstream files needed from `<gentoo_repo>/<cat>/<pkg>/files/` (`.cache/gentoo/`), preserve matrixOS-specific files/patches, verify every `${FILESDIR}` reference in all remaining ebuilds resolves, and remove only `files/` entries unreferenced by any remaining ebuild.
- **Target architecture**: matrixOS targets `amd64` (`x86-64-v3`). Watch `KEYWORDS` when bumping from upstream (some packages are stabilized to `amd64` here or rely on `../matrixos/build/seeders/*/portage/package.accept_keywords/`).

## 3. matrixOS / OSTree Invariants

When updating or auditing overridden packages, preserve changes that enforce these matrixOS/OSTree requirements (unless demonstrably fixed upstream):

- **OSTree `/etc` vs `/usr/etc` layout**: Avoid relative symlinks under `/etc` traversing upward into `/usr` (e.g. `media-video/pipewire` ALSA config symlinks must use absolute `/usr/share/...` paths).
- **OSTree zero mtimes**: OSTree normalizes deployed file mtimes to `0`, which breaks tools relying on binary/library mtimes for cache invalidation (e.g. `media-libs/mesa` on-disk shader cache patch).
- **OSTree initramfs & deployment layout**: Initramfs lives under `/usr/lib/modules/<kver>` (`sys-kernel/matrixos-initramfs`); `dev-util/ostree` carries matrixOS refspec, systemd-boot, bootloader swap fallback, and dracut unit-dir patches; `app-containers/snapd` carries OSTree mount/path patches.
- **SecureBoot & Bootloader chain**: Preserve `sys-boot/grub` `+sbat4` USE flag and `sbat.csv*`, `sys-boot/shim` dependency on `grub[sbat4]`, and `app-crypt/sbctl` custom `91-sbctl.install` + `sys-apps/pcsc-lite` runtime dependency.
- **matrixOS branding & desktop defaults**: Preserve `matrixos-artwork-{gnome,grub,plymouth}` integrations (`gnome-base/gdm`, `gnome-base/gnome-control-center`, `gnome-extra/gnome-shell-extension-dash-to-panel`, `sys-boot/grub`, `sys-boot/plymouth`) and drop upstream Gentoo logo tarballs/icons where replaced.
- **Kernel virtuals**: Keep `sys-kernel/matrixos-kernel` in `virtual/linux-sources`.

When unsure whether a local patch is still required or whether a package is pinned in seeder configs, check `../matrixos/build/seeders/*/portage/` (or `github.com/lxnay/matrixos`) and ask the user before dropping a patch.

## 4. Script & Tooling Conventions

- **Small, focused functions**: Keep functions in Python/Bash scripts short, single-purpose, and easy to scan (target ~15–40 lines). Decompose multi-step logic into small helpers and share common setup/tables instead of writing long, monolithic functions.
- **Bash scripts (`scripts/*.sh`)**: Use `set -euo pipefail`, quote all variable expansions (`"${var}"`), and keep side effects explicit.
- **Python scripts (`scripts/*.py`)**: Use Python 3 stdlib + the system `portage` module. Use `argparse`, provide `--dry-run` for any mutating script, avoid shell injection (pass argument lists to `subprocess.run`), and keep logic factored into testable functions.
- **Tests are required for scripts**: Every script in `scripts/` must be covered by automated tests under `scripts/tests/` (Python `test_*.py` unit tests and/or BATS `*_test.bats` end-to-end tests) and pass `./scripts/test.sh` before completion.
- **Do not hardcode machine-specific paths or require root**: Default the upstream Gentoo tree to `<repo>/.cache/gentoo` (auto-synced rootlessly via `scripts/sync-gentoo.py` whenever `.cache/gentoo` and `/var/db/repos/gentoo` are missing or older than 24h), route Portage/pkgcheck invocations through `scripts/portage_env.py` / `scripts/portage-run.py`, and keep paths overridable via CLI flags.

## 5. Never Rely on the User to Catch Your Bugs

Do not treat the user as a second-pass reviewer for correctness, broken manifests, missing `${FILESDIR}` patches, or missing edge cases. Perform a full adversarial self-audit of your own diff **before** reporting completion.

If an audit or task identifies multiple issues in scope, fix all of them (or explicitly confirm scope before stopping) rather than silently omitting harder fixes.

## 6. Mandatory Pre-Completion Self-Audit Checklist

Before declaring any change done or committing it, review your own diff line by line:

1. **Ebuild & Manifest integrity**:
   - Every modified/added/removed package has a freshly regenerated `Manifest` with no stale `EBUILD`/`AUX`/`DIST` entries.
   - Every `"${FILESDIR}/..."` path referenced in an ebuild exists in `files/`; no unintended orphan files remain.
   - `EAPI`, `KEYWORDS`, `SLOT`, `IUSE`, `REQUIRED_USE`, `DEPEND`/`RDEPEND`/`BDEPEND`/`PDEPEND` are consistent with upstream changes and matrixOS invariants.
2. **Patch & merge hygiene**:
   - All required matrixOS/OSTree/branding patches were preserved when bumping from upstream `::gentoo`.
   - Old upstream Gentoo bug workarounds were checked against the new upstream ebuild so obsolete hacks aren't carried blindly.
3. **Kernel quartet consistency**:
   - After kernel bumps or cleanups, `sys-kernel/matrixos-{kernel,initramfs,kconfig}` and `virtual/dist-kernel` remain aligned and `*.skel` files are untouched unless intentionally edited.
4. **Script safety, readability & edge cases**:
   - Keep added/modified functions small and single-purpose; avoid long, monolithic blocks.
   - Scripts handle `-rN` revisions, two-component versions (`7.3` vs `7.3.1`), `9999` live ebuilds, missing directories, and `--dry-run` cleanly without mutating git or disk state on dry runs.
   - `./scripts/test.sh` passes with zero failures whenever any file under `scripts/` is added or modified.

## 7. Required Verification Commands

Run all applicable checks after your final edit:

```bash
# Sync upstream Gentoo Portage snapshot rootlessly into .cache/gentoo/
./scripts/sync-gentoo.py

# Regenerate Manifest rootlessly for any touched package
./scripts/portage-run.py -- ebuild <category>/<pkg>/<pkg>-<ver>.ebuild manifest

# Optional: test unpack + patch application rootlessly in .cache/tmp/
./scripts/portage-run.py -- ebuild <category>/<pkg>/<pkg>-<ver>.ebuild clean prepare clean

# QA scan rootlessly on touched packages (or whole repo)
./scripts/portage-run.py -- pkgcheck scan --repo matrixos <category>/<pkg>

# Run all script tests (bash -n, Python unit tests, BATS tests)
./scripts/test.sh

# Dry-run maintenance scripts before running them for real
./scripts/clean-kernel.sh --dry-run
./scripts/check-kernel-updates.py
./scripts/check-upstream-updates.py --sync --max-age 6
```

Note: syncing `.cache/gentoo/` or fetching uncached distfiles during `ebuild ... manifest` requires network access (no root required). Report any environment/network limitations transparently rather than glossing over skipped checks.

## 8. Git & Commit Hygiene

- Keep commits small, focused, and logically stacked (one package or one script/feature per commit).
- Follow Gentoo overlay commit style: `<category>/<pkg>: <short summary>` (or `scripts: <short summary>`), explaining *why* in the commit message when non-obvious.
- Never rewrite published history (`git push --force`, amending pushed commits).
- For general ad-hoc edits, do **not** run `git push` unless explicitly instructed by the user. The automated maintenance skills (`auto-bump-packages`, `bump-kernel`, `clean-old-kernels`) **do** automatically stage, commit, and `git push` after all verification checks (`Manifest`, diff audit, `pkgcheck`) pass, unless the user requests dry-run/no-push.
