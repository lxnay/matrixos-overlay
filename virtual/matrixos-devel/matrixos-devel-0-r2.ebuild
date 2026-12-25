# Copyright 2026 matrixOS
# Distributed under the terms of the GNU General Public License v2

EAPI=8

DESCRIPTION="Virtual to pull in all matrixOS development packages"
SLOT="0"
KEYWORDS="amd64"

# From matrixos-overlay:
# >=app-crypt/sbctl-0.18
# sys-boot/grub
# sys-boot/plymouth
# >=sys-boot/shim-16.1

RDEPEND="
	app-arch/zstd
	>=app-crypt/sbctl-0.18
	app-eselect/eselect-repository
	app-portage/gentoolkit
	dev-libs/glib
	dev-vcs/git
	dev-util/ostree
	sys-apps/gptfdisk
	sys-apps/kmod
	sys-apps/systemd
	sys-apps/util-linux
	sys-boot/grub
	sys-boot/matrixos-artwork-grub
	sys-boot/matrixos-artwork-plymouth
	sys-boot/plymouth
	>=sys-boot/shim-16.1
	>=sys-fs/btrfs-progs-6.13
	sys-fs/compsize
	>=sys-fs/cryptsetup-2.4
	sys-fs/dosfstools
	sys-fs/e2fsprogs
	sys-fs/mtools
	sys-fs/xfsdump
	virtual/matrixos-setup
"
