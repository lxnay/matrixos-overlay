# Copyright 2026 matrixOS
# Distributed under the terms of the GNU General Public License v2

EAPI=8

inherit systemd udev

DESCRIPTION="Power, telemetry, RGB, and input tuning suite for ASUS ROG Flow Z13 (GZ302EA)"
HOMEPAGE="https://github.com/lxnay/zenpower"
SRC_URI="https://github.com/lxnay/${PN}/archive/refs/tags/v${PV}.tar.gz -> ${P}.tar.gz"

LICENSE="MIT"
SLOT="0"
KEYWORDS="amd64"
RESTRICT="binchecks strip"

RDEPEND="
	app-admin/ryzen_smu
	app-shells/bash
	dev-lang/python:*
	dev-libs/glib:2
	net-wireless/iw
	sys-apps/coreutils
	sys-apps/gawk
	sys-apps/grep
	sys-apps/sed
	sys-apps/systemd
	sys-power/power-profiles-daemon
	sys-power/RyzenAdj
"
BDEPEND="
	app-shells/bash
	dev-lang/python:*
	sys-apps/sed
	sys-devel/make
"

src_compile() {
	emake \
		PREFIX="${EPREFIX}/usr" \
		SYSCONFDIR="${EPREFIX}/etc" \
		SYSTEMD_UNITDIR="$(systemd_get_systemunitdir)" \
		UDEV_DIR="$(get_udevdir)" \
		SYSCTL_DIR="${EPREFIX}/usr/lib/sysctl.d"
}

src_test() {
	emake \
		PREFIX="${EPREFIX}/usr" \
		SYSCONFDIR="${EPREFIX}/etc" \
		SYSTEMD_UNITDIR="$(systemd_get_systemunitdir)" \
		UDEV_DIR="$(get_udevdir)" \
		SYSCTL_DIR="${EPREFIX}/usr/lib/sysctl.d" \
		check
}

src_install() {
	emake \
		PREFIX="${EPREFIX}/usr" \
		SYSCONFDIR="${EPREFIX}/etc" \
		SYSTEMD_UNITDIR="$(systemd_get_systemunitdir)" \
		UDEV_DIR="$(get_udevdir)" \
		SYSCTL_DIR="${EPREFIX}/usr/lib/sysctl.d" \
		DESTDIR="${D}" \
		install

	einstalldocs
}

pkg_postinst() {
	udev_reload
	systemd_reenable zenpower-tuner.service
	systemd_reenable zenpower-watch.service

	elog "zenpower feature flags can be toggled in /etc/zenpower.conf or via:"
	elog "  zenpower-tuner --set KEY=VAL"
	elog "Ensure your kernel cmdline uses amd_pstate=active (no amd_pstate=guided),"
	elog "workqueue.power_efficient=1, nmi_watchdog=0, and enable PPD GPU DPM via:"
	elog "  powerprofilesctl configure-action amdgpu_dpm --enable"
	elog "Run 'systemd-hwdb update && udevadm trigger /dev/input/event*' (or reboot)"
	elog "and reattach the keyboard folio to activate touchpad Disable-While-Typing."
}

pkg_postrm() {
	udev_reload
}
