# matrixOS Overlay Override Reference

Catalog of packages in `matrixos-overlay` that override `::gentoo`, why each override exists, and how to handle them during upstream bumps.

> Always re-verify against live `git log`, `diff -u` with the synced upstream Gentoo snapshot (`.cache/gentoo/`), and `../matrixos/build/seeders/*/portage/` (or `github.com/lxnay/matrixos`) because upstream Gentoo and matrixOS evolve over time.

## Packages Masked from `::gentoo` in matrixOS Seeders

Check `../matrixos/build/seeders/*/portage/package.mask/` — currently masked from `::gentoo`:

- `media-libs/mesa::gentoo` (requires OSTree mtime shader-cache patch)
- `gnome-extra/gnome-shell-extension-dash-to-panel::gentoo` (requires matrixOS panel dconf defaults)
- `sys-boot/grub::gentoo` (requires matrixOS theme + `+sbat4` SecureBoot support)
- `virtual/dist-kernel::gentoo` (managed by kernel quartet scripts; never bump from Gentoo)

Never drop a package from the overlay while it is still masked from `::gentoo` in matrixOS seeders without coordinating a change in `lxnay/matrixos`.

## Package-by-Package Override Classification

| Package | Category | Required Local Changes (KEEP) | Notes / Drop Conditions |
| :--- | :--- | :--- | :--- |
| `media-libs/mesa` | **OSTree** | `files/mesa-25-fix-mtime-cache-check-with-ostree.patch` in `PATCHES` | OSTree normalizes file mtimes to `0`, breaking Mesa's on-disk cache check. Drop stale old upstream Gentoo patches in `files/` when old ebuilds are removed. |
| `media-video/pipewire` | **OSTree** | Absolute ALSA symlinks (`dosym /usr/share/alsa/alsa.conf.d/{50-pipewire,99-pipewire-default-hook}.conf /etc/alsa/conf.d/...`) instead of `../../../usr/share/...` | OSTree's `/usr/etc` layout breaks relative `/etc` -> `/usr/share` symlinks in `alsa-lib`. Prune stale upstream patches in `files/` (`pipewire-1.4.6-*`) once no remaining ebuild references them. |
| `dev-util/ostree` | **OSTree** | `0001-status-Include-deployment-origin-refspec-as-refspec-.patch`, `ostree-2025.7-systemd-boot-support.patch`, `0005-swap_bootloader-add-a-fallback-to-regular-rename-whe.patch`, `0008-boot-dracut-use-systemdsystemunitdir-instead-of-syst.patch`; unslotted `grub? ( sys-boot/grub:2 )`; `KEYWORDS="amd64 ..."` | Check each patch against new upstream `ostree` releases; some patches may be merged upstream over time — ask user if unsure. |
| `app-containers/snapd` | **OSTree** | `files/snapd-support-ostree*.patch`, `files/snap.mount`, systemd/polkit adjustments | Check patch applicability carefully on any upstream bump; ask user before major version jumps. |
| `app-crypt/sbctl` | **SecureBoot / OSTree** | Custom `files/91-sbctl.install` for kernel-install; `sys-apps/pcsc-lite` in `COMMON_DEPEND`/`RDEPEND` (upstream only puts it in `DEPEND`); `KEYWORDS="amd64"` | Check if upstream fixed `RDEPEND` for `pcsc-lite`; `91-sbctl.install` must remain unless upstream adopts compatible behavior. |
| `sys-boot/grub` | **SecureBoot & Branding** | `+sbat4` USE flag + `files/sbat.csv*` generation/installation (`/usr/share/grub/sbat.csv`, `grub,5` / `grub.gentoo,1`); `branding? ( sys-boot/matrixos-artwork-grub )`; `GRUB_THEME="/boot/grub/themes/matrixos-theme/theme.txt"` | High-impact bootloader package! `sys-boot/shim` directly depends on `>=sys-boot/grub-2.14[sbat4]`, and upstream `grub-2.16+` drops `/usr/share/grub/sbat.csv` in favor of `${ED}/usr/lib/grub/${target}/sbat.csv`. **Never drop `+sbat4` or change SBAT handling** unless the exact generated SBAT CSV / `.sbat` EFI section is proven compatible and the user explicitly approves. |
| `sys-boot/shim` | **SecureBoot** | `DEPEND=">=sys-boot/grub-2.14[sbat4]"` | Upstream `shim-16.1_p8` refactored `FEDORA_PR` into `_pN` (`MAJORMINOR_V`/`PATCH_V`) and added `RPM_COMPRESS_TYPE=zstd`. Always keep `grub[sbat4]` dep unless `grub`'s SBAT equivalence has been explicitly proven and approved by the user. |
| `sys-boot/plymouth` | **Branding** | `sys-boot/matrixos-artwork-plymouth` dep; custom `files/plymouthd.conf`; drop Gentoo `gentoo-logo.png` `SRC_URI` and remove `bizcom.png` (owned by artwork package) | Major bump (`22.x` -> `24.x`) may change `plymouthd.conf` format or Meson build system — verify `plymouthd.conf` compatibility and ask user if build/config layout changed. |
| `gnome-base/gdm` | **Branding** | `x11-themes/matrixos-artwork-gnome` in `RDEPEND`; `files/matrixos-logo.patch`; remove Gentoo `tango-gentoo` `SRC_URI` & `newicon` | Keep `files/gdm-pam-openrc.patch` synced with upstream Gentoo if still used; prune old upstream `gdm-48`/`49` patches no longer referenced. |
| `gnome-base/gnome-control-center` | **Branding** | `-Ddistributor_logo=/usr/share/pixmaps/matrixos-logo-lightmode.svg`, `-Ddark_mode_distributor_logo=/usr/share/pixmaps/matrixos-logo-darkmode.svg`; stabilized `KEYWORDS="amd64 ..."` | Straightforward rebase onto new upstream ebuild. |
| `gnome-extra/gnome-shell-extension-dash-to-panel` | **Branding / Defaults** | Install `files/00-matrixos-dash-to-panel-settings` into `/etc/dconf/db/matrixos.d`; drop Gentoo `tango-gentoo` `SRC_URI` & icon install | Straightforward rebase onto new upstream ebuild. |
| `virtual/linux-sources` | **Kernel** | Add `sys-kernel/matrixos-kernel` to `RDEPEND` | Trivial rebase onto new upstream Gentoo revision (e.g. `3-r9`). |
| `dev-libs/libjcat` | **Upstream Workaround** | Move `use vala && vala_setup` from `pkg_setup()` to `src_prepare()` | **Drop package from overlay** (after confirming with user) once upstream Gentoo moves `vala_setup` out of `pkg_setup()`. |
| `x11-misc/colord` | **Upstream Workaround** | Move `use vala && vala_setup` from `pkg_setup()` to `src_prepare()` | **Drop package from overlay** (after confirming with user) once upstream Gentoo moves `vala_setup` out of `pkg_setup()`. |
| `sys-libs/snapd-glib` | **Upstream Workaround** | Move `vala_setup` from `pkg_setup()` to `src_prepare()`; `KEYWORDS="amd64"` | Check upstream `snapd-glib-1.72` — if `vala_setup` is still in `pkg_setup()`, keep workaround on bump; if fixed upstream, ask user about dropping the override. |
| `media-video/celluloid` | **Upstream Workaround** | Add `media-libs/nv-codec-headers` to `BDEPEND` | **Drop package from overlay** (after confirming with user) once upstream Gentoo adds `nv-codec-headers` or no longer needs it. |
| `app-admin/ryzen_smu` | **Ahead of Gentoo** | Newer snapshot (`0.1.7_p20260815`) for kernel 7.2+ support | Drop once `::gentoo` catches up to a kernel-compatible release. |
| `virtual/libudev` | **Ahead of Gentoo** | Newer version (`260.1`) ahead of `::gentoo` (`257`) | Drop once `::gentoo` catches up. |
